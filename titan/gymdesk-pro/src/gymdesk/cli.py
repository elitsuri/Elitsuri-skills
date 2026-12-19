"""Command-line interface for GymDesk Pro.

The CLI is a thin adapter over the store, service, CSV, report, and
web layers. It owns argument parsing, human-readable output, and clean
error handling: domain errors are reported as ``error: ...`` on
stderr with exit code 1 and never as a Python traceback; argparse
usage errors exit 2; success exits 0.

Conventions shared with the rest of the package:

* Money is an integer number of cents; flags are named ``--*-cents``
  (for example ``--price-cents 5000`` means 50.00). Floats never carry
  money, and no currency symbol is assumed.
* Dates are ISO ``YYYY-MM-DD``; periods are ``YYYY-MM``; times are
  24-hour ``HH:MM``.
* ``--as-of`` overrides the current date wherever a command depends
  on "today", for deterministic output.

The web UI token comes from an environment variable only (default
``GYMDESK_TOKEN``, selectable with ``--token-env VAR``). It is never
accepted as a command-line value, where it would leak into shell
history and process listings. On a loopback bind with no token in the
environment, the web layer generates one and prints it once to
stderr; a non-loopback bind without a token fails closed.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import sqlite3
import sys
from datetime import date
from typing import Optional, Sequence

from .errors import GymDeskError, ValidationError

__all__ = ["main", "build_parser"]

_INT_RE = re.compile(r"^-?\d+$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
#: Longest digit string accepted for an integer argument; checked
#: before int() so absurd inputs cannot trip Python's int-parsing
#: digit limit and leak a traceback.
_MAX_INT_DIGITS = 18
#: CSV import reads at most this many characters (plus one to detect
#: overflow) from a file or stdin, however large the input really is.
#: The CSV layer enforces its own tighter 5 MiB bound.
_MAX_IMPORT_CHARS = 10_000_000

_MEMBER_STATUSES = ("active", "archived")
_PLAN_STATUSES = ("active", "archived")
_TRAINER_STATUSES = ("active", "archived")
_SUBSCRIPTION_STATUSES = ("active", "frozen", "expired", "cancelled")
_BOOKING_STATUSES = ("booked", "waitlisted", "cancelled", "attended", "no_show")
_CHECKIN_METHODS = ("manual", "card", "app", "other")
_PAYMENT_METHODS = ("bank", "cash", "card", "cheque", "other")
_REPORT_KINDS = ("dashboard", "arrears", "expiring", "utilization", "inactive")
_CSV_ENTITIES = ("members", "plans", "trainers", "payments")
_DEFAULT_TOKEN_ENV = "GYMDESK_TOKEN"


# ---------------------------------------------------------------------------
# Input parsing helpers
# ---------------------------------------------------------------------------

def _echo(value) -> str:
    """Truncated, escaped repr of user input for error messages.

    A huge int or a lone surrogate in the input must not turn an
    error message into a crash, so the text is escaped to one line
    and truncated before it is shown.
    """
    text = _one_line(value)
    if len(text) > 80:
        text = text[:77] + "..."
    return repr(text)


def _one_line(value) -> str:
    """Escape user text so it cannot forge extra output lines.

    Newlines/tabs in stored text are shown as literal ``\\n``/``\\t``
    escapes; other control, surrogate, or bidi/format characters
    become ``\\uXXXX``. Ordinary text is unchanged.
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
            or 0xD800 <= ord(ch) <= 0xDFFF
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


def _as_of_arg(value: Optional[str]) -> str:
    """Resolve --as-of (validated by the domain layer) or today."""
    if value:
        from .domain import validate_date

        return validate_date(value, "as_of")
    return date.today().isoformat()


def _date_or_today(value: Optional[str], field: str) -> str:
    if value:
        from .domain import validate_date

        return validate_date(value, field)
    return date.today().isoformat()


def _is_loopback_host(host: str) -> bool:
    if host.lower() in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _fmt_cents(cents) -> str:
    from .domain import format_cents

    return format_cents(cents)


def _kv(pairs) -> str:
    """Render (key, value) pairs as one ``key=value`` line.

    Keys ending in ``_cents`` are shown twice: formatted for humans
    under the bare name and raw under the ``_cents`` name, so output
    stays both readable and machine-greppable, e.g.
    ``price=50.00 price_cents=5000``.
    """
    parts = []
    for key, value in pairs:
        if value is None:
            parts.append(f"{key}=")
        elif key.endswith("_cents") and type(value) is int:
            parts.append(f"{key[:-6]}={_fmt_cents(value)}")
            parts.append(f"{key}={value}")
        elif isinstance(value, dict):
            inner = " ".join(
                f"{k}={_one_line(v)}" for k, v in sorted(value.items())
            )
            parts.append(f"{key}={{{inner}}}")
        elif isinstance(value, (list, tuple)):
            parts.append(f"{key}={_one_line(','.join(str(v) for v in value))}")
        else:
            parts.append(f"{key}={_one_line(value)}")
    return " ".join(parts)


def _print_dict(data: dict, prefix: str = "") -> None:
    for key in sorted(data):
        value = data[key]
        if isinstance(value, dict):
            _print_dict(value, prefix=f"{prefix}{key}.")
        else:
            print(_kv([(f"{prefix}{key}", value)]))


def _print_member(m) -> None:
    print(_kv([
        ("id", m.id), ("name", m.name), ("email", m.email),
        ("phone", m.phone), ("status", m.status),
        ("joined_on", m.joined_on),
    ]))


def _print_plan(p) -> None:
    print(_kv([
        ("id", p.id), ("name", p.name),
        ("duration_days", p.duration_days),
        ("price_cents", p.price_cents),
        ("max_checkins", p.max_checkins), ("status", p.status),
    ]))


def _print_trainer(t) -> None:
    print(_kv([
        ("id", t.id), ("name", t.name), ("specialty", t.specialty),
        ("status", t.status),
    ]))


def _print_subscription(s) -> None:
    print(_kv([
        ("id", s.id), ("member_id", s.member_id), ("plan_id", s.plan_id),
        ("start_on", s.start_on), ("end_on", s.end_on),
        ("price_cents", s.price_cents), ("status", s.status),
        ("frozen_days_total", s.frozen_days_total),
    ]))


def _print_session(s) -> None:
    print(_kv([
        ("id", s.id), ("trainer_id", s.trainer_id), ("title", s.title),
        ("session_on", s.session_on), ("start_time", s.start_time),
        ("duration_min", s.duration_min), ("capacity", s.capacity),
        ("room", s.room),
    ]))


def _print_booking(b) -> None:
    print(_kv([
        ("id", b.id), ("session_id", b.session_id),
        ("member_id", b.member_id), ("status", b.status),
        ("booked_on", b.booked_on),
    ]))


def _print_checkin(c) -> None:
    print(_kv([
        ("id", c.id), ("member_id", c.member_id),
        ("checked_on", c.checked_on), ("method", c.method),
    ]))


def _print_payment(p) -> None:
    print(_kv([
        ("id", p.id), ("subscription_id", p.subscription_id),
        ("amount_cents", p.amount_cents), ("paid_on", p.paid_on),
        ("method", p.method), ("reference", p.reference),
    ]))


def _print_rows(rows, empty_message: str) -> None:
    if not rows:
        print(empty_message)
    for row in rows:
        if isinstance(row, dict):
            print(_kv(list(row.items())))
        else:
            print(_one_line(row))


def _print_result(result, printer, fetch) -> None:
    """Print a service result, tolerating entity/dict/None returns.

    The contract fixes the state change for freeze/unfreeze/cancel/
    attendance but not every return value, so a ``None`` result is
    re-read through ``fetch`` and a dict is printed as-is.
    """
    if result is None:
        printer(fetch())
    elif isinstance(result, dict):
        _print_dict(result)
    else:
        printer(result)


# ---------------------------------------------------------------------------
# Command handlers (each returns an exit code)
# ---------------------------------------------------------------------------

def _open(args):
    from .services import GymService
    from .store import Store

    store = Store(args.db)
    store.init_schema()
    return store, GymService(store)


def _cmd_init(args) -> int:
    store, _service = _open(args)
    try:
        print(f"Initialized GymDesk database at {_one_line(args.db)}")
        _print_dict(store.counts())
    finally:
        store.close()
    return 0


def _cmd_demo(args) -> int:
    store, service = _open(args)
    try:
        result = service.seed_demo()
        print("Seeded fictional demo data (DEMO-prefixed names).")
        if isinstance(result, dict):
            _print_dict(result)
    finally:
        store.close()
    return 0


def _cmd_dashboard(args) -> int:
    store, service = _open(args)
    try:
        data = service.dashboard(_as_of_arg(args.as_of))
        if isinstance(data, dict):
            counts = data.get("counts")
            if isinstance(counts, dict):
                for key in sorted(counts):
                    print(_kv([(f"counts.{key}", counts[key])]))
                data = {k: v for k, v in data.items() if k != "counts"}
            _print_dict(data)
        else:
            print(_one_line(data))
    finally:
        store.close()
    return 0


def _cmd_member_add(args) -> int:
    store, service = _open(args)
    try:
        member = service.create_member(
            name=args.name, email=args.email, phone=args.phone,
            joined_on=_date_or_today(args.joined_on, "joined_on"),
        )
        _print_member(member)
    finally:
        store.close()
    return 0


def _cmd_member_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_members(status=args.status)
        if not rows:
            print("No members.")
        for member in rows:
            _print_member(member)
    finally:
        store.close()
    return 0


def _cmd_member_archive(args) -> int:
    store, service = _open(args)
    try:
        _print_member(service.archive_member(args.id))
    finally:
        store.close()
    return 0


def _cmd_plan_add(args) -> int:
    store, service = _open(args)
    try:
        plan = service.create_plan(
            name=args.name, duration_days=args.duration_days,
            price_cents=args.price_cents, max_checkins=args.max_checkins,
        )
        _print_plan(plan)
    finally:
        store.close()
    return 0


def _cmd_plan_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_plans(status=args.status)
        if not rows:
            print("No plans.")
        for plan in rows:
            _print_plan(plan)
    finally:
        store.close()
    return 0


def _cmd_plan_archive(args) -> int:
    store, service = _open(args)
    try:
        _print_plan(service.archive_plan(args.id))
    finally:
        store.close()
    return 0


def _cmd_trainer_add(args) -> int:
    store, service = _open(args)
    try:
        trainer = service.create_trainer(
            name=args.name, specialty=args.specialty)
        _print_trainer(trainer)
    finally:
        store.close()
    return 0


def _cmd_trainer_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_trainers(status=args.status)
        if not rows:
            print("No trainers.")
        for trainer in rows:
            _print_trainer(trainer)
    finally:
        store.close()
    return 0


def _cmd_trainer_archive(args) -> int:
    store, service = _open(args)
    try:
        _print_trainer(service.archive_trainer(args.id))
    finally:
        store.close()
    return 0


def _cmd_subscription_add(args) -> int:
    store, service = _open(args)
    try:
        sub = service.create_subscription(
            member_id=args.member_id, plan_id=args.plan_id,
            start_on=_date_or_today(args.start_on, "start_on"),
        )
        _print_subscription(sub)
    finally:
        store.close()
    return 0


def _cmd_subscription_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_subscriptions(
            member_id=args.member_id, status=args.status)
        if not rows:
            print("No subscriptions.")
        for sub in rows:
            _print_subscription(sub)
    finally:
        store.close()
    return 0


def _cmd_subscription_freeze(args) -> int:
    store, service = _open(args)
    try:
        result = service.freeze_subscription(args.id, args.days)
        _print_result(result, _print_subscription,
                      lambda: store.get_subscription(args.id))
    finally:
        store.close()
    return 0


def _cmd_subscription_unfreeze(args) -> int:
    store, service = _open(args)
    try:
        result = service.unfreeze_subscription(args.id)
        _print_result(result, _print_subscription,
                      lambda: store.get_subscription(args.id))
    finally:
        store.close()
    return 0


def _cmd_subscription_cancel(args) -> int:
    store, service = _open(args)
    try:
        result = service.cancel_subscription(args.id)
        _print_result(result, _print_subscription,
                      lambda: store.get_subscription(args.id))
    finally:
        store.close()
    return 0


def _cmd_expire(args) -> int:
    store, service = _open(args)
    try:
        as_of = _as_of_arg(args.as_of)
        count = service.expire_subscriptions(as_of)
        print(_kv([("expired", count), ("as_of", as_of)]))
    finally:
        store.close()
    return 0


def _cmd_session_add(args) -> int:
    store, service = _open(args)
    try:
        session = service.create_session(
            trainer_id=args.trainer_id, title=args.title,
            session_on=args.session_on, start_time=args.start_time,
            duration_min=args.duration_min, capacity=args.capacity,
            room=args.room,
        )
        _print_session(session)
    finally:
        store.close()
    return 0


def _cmd_session_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_sessions(
            trainer_id=args.trainer_id, session_on=args.on)
        if not rows:
            print("No class sessions.")
        for session in rows:
            _print_session(session)
    finally:
        store.close()
    return 0


def _cmd_book(args) -> int:
    store, service = _open(args)
    try:
        booking = service.book_class(
            session_id=args.session_id, member_id=args.member_id,
            booked_on=args.booked_on,
        )
        _print_booking(booking)
    finally:
        store.close()
    return 0


def _cmd_booking_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_bookings(
            session_id=args.session_id, member_id=args.member_id,
            status=args.status)
        if not rows:
            print("No bookings.")
        for booking in rows:
            _print_booking(booking)
    finally:
        store.close()
    return 0


def _cmd_booking_cancel(args) -> int:
    store, service = _open(args)
    try:
        result = service.cancel_booking(args.id)
        _print_result(result, _print_booking,
                      lambda: store.get_booking(args.id))
    finally:
        store.close()
    return 0


def _cmd_booking_attend(args) -> int:
    store, service = _open(args)
    try:
        result = service.mark_attendance(
            args.id, attended=not args.no_show)
        _print_result(result, _print_booking,
                      lambda: store.get_booking(args.id))
    finally:
        store.close()
    return 0


def _cmd_checkin(args) -> int:
    store, service = _open(args)
    try:
        checkin = service.check_in(
            member_id=args.member_id,
            checked_on=_date_or_today(args.on, "checked_on"),
            method=args.method,
        )
        _print_checkin(checkin)
    finally:
        store.close()
    return 0


def _cmd_payment_add(args) -> int:
    store, service = _open(args)
    try:
        payment = service.record_payment(
            subscription_id=args.subscription_id,
            amount_cents=args.amount_cents,
            paid_on=_date_or_today(args.paid_on, "paid_on"),
            method=args.method, reference=args.reference,
        )
        _print_payment(payment)
    finally:
        store.close()
    return 0


def _cmd_payment_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_payments(
            subscription_id=args.subscription_id, period=args.period)
        if not rows:
            print("No payments.")
        for payment in rows:
            _print_payment(payment)
    finally:
        store.close()
    return 0


def _cmd_balance(args) -> int:
    store, service = _open(args)
    try:
        _print_dict(service.subscription_balance(args.subscription_id))
    finally:
        store.close()
    return 0


def _cmd_arrears(args) -> int:
    store, service = _open(args)
    try:
        _print_rows(service.arrears(_as_of_arg(args.as_of)), "No arrears.")
    finally:
        store.close()
    return 0


def _cmd_expiring(args) -> int:
    store, service = _open(args)
    try:
        _print_rows(
            service.expiring(
                _as_of_arg(args.as_of), within_days=args.within_days),
            "No subscriptions expiring within the window.",
        )
    finally:
        store.close()
    return 0


def _cmd_utilization(args) -> int:
    store, service = _open(args)
    try:
        on = None
        if args.on:
            from .domain import validate_date

            on = validate_date(args.on, "session_on")
        _print_rows(
            service.class_utilization(session_on=on),
            "No class sessions.",
        )
    finally:
        store.close()
    return 0


def _cmd_inactive(args) -> int:
    store, service = _open(args)
    try:
        _print_rows(
            service.inactive_members(
                _as_of_arg(args.as_of), days=args.days),
            "No inactive members.",
        )
    finally:
        store.close()
    return 0


def _cmd_revenue(args) -> int:
    store, service = _open(args)
    try:
        data = service.revenue(args.from_period, args.to_period)
        if isinstance(data, dict):
            by_period = data.get("by_period") or []
            totals = {k: v for k, v in data.items() if k != "by_period"}
            _print_dict(totals)
            # One key=value line per period; never a Python dict repr.
            for row in by_period:
                if isinstance(row, dict):
                    print(_kv(list(row.items())))
                else:
                    print(_one_line(row))
        else:
            print(_one_line(data))
    finally:
        store.close()
    return 0


def _cmd_report(args) -> int:
    from . import reports

    store, service = _open(args)
    try:
        as_of = _as_of_arg(args.as_of)
        if args.kind == "dashboard":
            text = reports.dashboard_report(service, as_of)
        elif args.kind == "arrears":
            text = reports.arrears_report(service, as_of)
        elif args.kind == "expiring":
            text = reports.expiring_report(
                service, as_of, within_days=args.within_days)
        elif args.kind == "utilization":
            text = reports.utilization_report(service, session_on=args.on)
        elif args.kind == "inactive":
            text = reports.inactive_report(service, as_of, days=args.days)
        else:  # pragma: no cover - argparse choices guard this
            raise ValidationError(f"unknown report kind {_echo(args.kind)}")
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    finally:
        store.close()
    return 0


def _cmd_export(args) -> int:
    from .io_csv import export_csv

    store, _service = _open(args)
    try:
        text = export_csv(store, args.entity)
    finally:
        store.close()
    if not args.out or args.out == "-":
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
    else:
        # Exports contain member/payment data: create owner-only
        # (0600) and tighten an existing file to match.
        fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except (OSError, AttributeError):
            pass  # e.g. Windows has no fchmod; creation mode stands
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        print(f"Exported {args.entity} to {_one_line(args.out)}")
    return 0


def _cmd_import(args) -> int:
    from .io_csv import import_csv

    if args.file == "-":
        text = sys.stdin.read(_MAX_IMPORT_CHARS + 1)
    else:
        with open(args.file, "r", encoding="utf-8", newline="") as handle:
            text = handle.read(_MAX_IMPORT_CHARS + 1)
    if len(text) > _MAX_IMPORT_CHARS:
        raise ValidationError("import input is too large")
    store, service = _open(args)
    try:
        result = import_csv(service, args.entity, text)
    finally:
        store.close()
    print(f"imported={result.get('imported', 0)} entity={args.entity}")
    errors = result.get("errors", [])
    for error in errors:
        message = error.get("message", error.get("error", ""))
        print(
            f"error: row {error.get('row', '?')}: {_one_line(message)}",
            file=sys.stderr,
        )
    return 1 if errors else 0


def _cmd_serve(args) -> int:
    from .web import serve

    if not isinstance(args.host, str) or not args.host.strip():
        raise ValidationError("serve --host must be a non-empty host")
    if type(args.port) is not int or not 1 <= args.port <= 65535:
        raise ValidationError(
            f"serve --port must be between 1 and 65535, got {args.port}")
    if not _ENV_NAME_RE.match(args.token_env or ""):
        raise ValidationError(
            f"serve --token-env must name an environment variable, "
            f"got {_echo(args.token_env)}")
    token = os.environ.get(args.token_env) or None
    if token is None and not _is_loopback_host(args.host.strip()):
        # Fail closed: never serve a network-facing bind with a
        # generated token the operator did not choose.
        raise ValidationError(
            f"{args.token_env} must be set when serving on a "
            f"non-loopback host ({args.host}); refusing to generate "
            "a token for a network-facing bind")
    # Make sure the database exists before handing its path to the
    # web layer, so a bad path fails here with a clean error.
    store, _service = _open(args)
    store.close()
    try:
        serve(args.db, host=args.host.strip(), port=args.port, token=token)
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gymdesk",
        # No option abbreviations: "--token <value>" must not be
        # silently read as "--token-env <value>".
        allow_abbrev=False,
        description=(
            "GymDesk Pro: gym and fitness-studio management (members, "
            "plans, trainers, subscriptions, class sessions, bookings "
            "with waitlists, check-ins, payments, arrears, reports). "
            "Money flags are integer cents "
            "(--price-cents 5000 means 50.00); dates are YYYY-MM-DD; "
            "periods are YYYY-MM; times are 24-hour HH:MM."
        ),
    )
    parser.add_argument(
        "--db", default="gymdesk.db",
        help="SQLite database path (default: gymdesk.db)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, handler, help_text):
        p = sub.add_parser(name, help=help_text, allow_abbrev=False)
        p.set_defaults(handler=handler)
        return p

    def as_of(p):
        p.add_argument(
            "--as-of", default=None, metavar="YYYY-MM-DD",
            help="date to evaluate as of (default: today)")

    add("init", _cmd_init, "create/open the database and show counts")
    add("demo", _cmd_demo, "seed fictional DEMO data (empty database only)")

    p = add("dashboard", _cmd_dashboard, "gym dashboard summary")
    as_of(p)

    p = add("member-add", _cmd_member_add, "add a member")
    p.add_argument("--name", required=True)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--joined-on", default=None, metavar="YYYY-MM-DD",
                   help="default: today")

    p = add("member-list", _cmd_member_list, "list members")
    p.add_argument("--status", default=None, choices=_MEMBER_STATUSES)

    p = add("member-archive", _cmd_member_archive,
            "archive an existing member (retire, never delete)")
    p.add_argument("--id", required=True, type=_int_arg)

    p = add("plan-add", _cmd_plan_add, "add a membership plan")
    p.add_argument("--name", required=True)
    p.add_argument("--duration-days", required=True, type=_int_arg,
                   help="plan length in days, 1-730")
    p.add_argument("--price-cents", required=True, type=_int_arg,
                   help="plan price in integer cents (5000 = 50.00)")
    p.add_argument("--max-checkins", default=0, type=_int_arg,
                   help="check-in cap per subscription term; "
                        "0 means unlimited (default: 0)")

    p = add("plan-list", _cmd_plan_list, "list plans")
    p.add_argument("--status", default=None, choices=_PLAN_STATUSES)

    p = add("plan-archive", _cmd_plan_archive,
            "archive an existing plan (retire, never delete)")
    p.add_argument("--id", required=True, type=_int_arg)

    p = add("trainer-add", _cmd_trainer_add, "add a trainer")
    p.add_argument("--name", required=True)
    p.add_argument("--specialty", default="")

    p = add("trainer-list", _cmd_trainer_list, "list trainers")
    p.add_argument("--status", default=None, choices=_TRAINER_STATUSES)

    p = add("trainer-archive", _cmd_trainer_archive,
            "archive an existing trainer (retire, never delete)")
    p.add_argument("--id", required=True, type=_int_arg)

    p = add("subscription-add", _cmd_subscription_add,
            "start a subscription (price and end date come from the plan)")
    p.add_argument("--member-id", required=True, type=_int_arg)
    p.add_argument("--plan-id", required=True, type=_int_arg)
    p.add_argument("--start-on", default=None, metavar="YYYY-MM-DD",
                   help="default: today")

    p = add("subscription-list", _cmd_subscription_list,
            "list subscriptions")
    p.add_argument("--member-id", default=None, type=_int_arg)
    p.add_argument("--status", default=None,
                   choices=_SUBSCRIPTION_STATUSES)

    p = add("subscription-freeze", _cmd_subscription_freeze,
            "freeze an active subscription, extending its end date")
    p.add_argument("--id", required=True, type=_int_arg)
    p.add_argument("--days", required=True, type=_int_arg,
                   help="freeze length in days, 1-90")

    p = add("subscription-unfreeze", _cmd_subscription_unfreeze,
            "unfreeze a frozen subscription")
    p.add_argument("--id", required=True, type=_int_arg)

    p = add("subscription-cancel", _cmd_subscription_cancel,
            "cancel an active or frozen subscription")
    p.add_argument("--id", required=True, type=_int_arg)

    p = add("expire", _cmd_expire,
            "expire active subscriptions that ended before --as-of")
    as_of(p)

    p = add("session-add", _cmd_session_add, "schedule a class session")
    p.add_argument("--trainer-id", required=True, type=_int_arg)
    p.add_argument("--title", required=True)
    p.add_argument("--session-on", "--on", required=True,
                   dest="session_on", metavar="YYYY-MM-DD")
    p.add_argument("--start-time", required=True, metavar="HH:MM",
                   help="24-hour start time, e.g. 18:30")
    p.add_argument("--duration-min", required=True, type=_int_arg,
                   help="session length in minutes, 5-480")
    p.add_argument("--capacity", required=True, type=_int_arg,
                   help="seats available, 1-500")
    p.add_argument("--room", default="")

    p = add("session-list", _cmd_session_list, "list class sessions")
    p.add_argument("--trainer-id", default=None, type=_int_arg)
    p.add_argument("--on", default=None, metavar="YYYY-MM-DD",
                   help="only sessions on this date")

    p = add("book", _cmd_book,
            "book a member into a session (waitlists when full)")
    p.add_argument("--session-id", required=True, type=_int_arg)
    p.add_argument("--member-id", required=True, type=_int_arg)
    p.add_argument("--booked-on", default=None, metavar="YYYY-MM-DD",
                   help="booking date (default: the session date)")

    p = add("booking-list", _cmd_booking_list, "list bookings")
    p.add_argument("--session-id", default=None, type=_int_arg)
    p.add_argument("--member-id", default=None, type=_int_arg)
    p.add_argument("--status", default=None, choices=_BOOKING_STATUSES)

    p = add("booking-cancel", _cmd_booking_cancel,
            "cancel a booking (promotes the earliest eligible "
            "waitlisted member)")
    p.add_argument("--id", required=True, type=_int_arg)

    p = add("booking-attend", _cmd_booking_attend,
            "mark a booked member attended (or --no-show)")
    p.add_argument("--id", required=True, type=_int_arg)
    p.add_argument("--no-show", action="store_true",
                   help="mark as no-show instead of attended")

    p = add("checkin", _cmd_checkin, "check a member in for a day")
    p.add_argument("--member-id", required=True, type=_int_arg)
    p.add_argument("--on", default=None, metavar="YYYY-MM-DD",
                   help="check-in date (default: today)")
    p.add_argument("--method", default="manual", choices=_CHECKIN_METHODS)

    p = add("payment-add", _cmd_payment_add,
            "record a payment against a subscription")
    p.add_argument("--subscription-id", required=True, type=_int_arg)
    p.add_argument("--amount-cents", required=True, type=_int_arg,
                   help="payment amount in integer cents (5000 = 50.00)")
    p.add_argument("--paid-on", default=None, metavar="YYYY-MM-DD",
                   help="default: today")
    p.add_argument("--method", default="card", choices=_PAYMENT_METHODS)
    p.add_argument("--reference", default="")

    p = add("payment-list", _cmd_payment_list, "list payments")
    p.add_argument("--subscription-id", default=None, type=_int_arg)
    p.add_argument("--period", default=None, metavar="YYYY-MM",
                   help="only payments paid in this period")

    p = add("balance", _cmd_balance, "price vs paid for one subscription")
    p.add_argument("--subscription-id", required=True, type=_int_arg)

    p = add("arrears", _cmd_arrears,
            "subscriptions in arrears, largest first")
    as_of(p)

    p = add("expiring", _cmd_expiring, "active subscriptions expiring soon")
    as_of(p)
    p.add_argument("--within-days", default=30, type=_int_arg)

    p = add("utilization", _cmd_utilization,
            "class fill rates (booked/waitlisted/attended/no-show)")
    p.add_argument("--on", default=None, metavar="YYYY-MM-DD",
                   help="only sessions on this date")

    p = add("inactive", _cmd_inactive,
            "members with a live subscription but no recent check-in")
    as_of(p)
    p.add_argument("--days", default=30, type=_int_arg,
                   help="look-back window in days (default: 30)")

    p = add("revenue", _cmd_revenue,
            "collected and contracted revenue over a period range")
    p.add_argument("--from", required=True, dest="from_period",
                   metavar="YYYY-MM")
    p.add_argument("--to", required=True, dest="to_period", metavar="YYYY-MM")

    p = add("report", _cmd_report, "print a Markdown report")
    p.add_argument("kind", choices=_REPORT_KINDS)
    as_of(p)
    p.add_argument("--within-days", default=30, type=_int_arg,
                   help="window for the expiring report")
    p.add_argument("--days", default=30, type=_int_arg,
                   help="look-back window for the inactive report")
    p.add_argument("--on", default=None, metavar="YYYY-MM-DD",
                   help="date filter for the utilization report")

    p = add("export", _cmd_export,
            "export CSV to stdout, or to --out FILE (owner-only)")
    p.add_argument("entity", choices=_CSV_ENTITIES)
    p.add_argument("--out", default=None, metavar="FILE")

    p = add("import", _cmd_import, "import CSV from FILE ('-' = stdin)")
    p.add_argument("entity", choices=_CSV_ENTITIES)
    p.add_argument("file")

    p = add("serve", _cmd_serve,
            "serve the local token-authenticated web UI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", default=8765, type=_int_arg)
    p.add_argument(
        "--token-env", default=_DEFAULT_TOKEN_ENV, metavar="VAR",
        help="environment variable holding the access token "
             f"(default: {_DEFAULT_TOKEN_ENV}); the token itself is "
             "never taken from the command line")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except BrokenPipeError:  # downstream closed pipe
        return 1
    except GymDeskError as exc:
        print(f"error: {_one_line(exc)}", file=sys.stderr)
        return 1
    except UnicodeDecodeError:
        # e.g. a CSV import file that is not valid UTF-8.
        print("error: input is not valid UTF-8 text", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError) as exc:
        # OSError: unreadable import file, unwritable export path,
        # port in use. ValueError: web-layer validation. Never a
        # traceback for an operator-facing failure.
        print(f"error: {_one_line(exc)}", file=sys.stderr)
        return 1
