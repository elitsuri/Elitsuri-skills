"""Command-line interface for PropertyDesk Pro.

The CLI is a thin adapter over the store, service, CSV, report, and
web layers. It owns argument parsing, human-readable output, and clean
error handling: domain errors are reported as ``error: ...`` on
stderr with exit code 1 and never as a Python traceback; argparse
usage errors exit 2; success exits 0.

Conventions shared with the rest of the package:

* Money is an integer number of cents; flags are named ``--*-cents``
  (for example ``--monthly-rent-cents 120000`` means 1200.00). Floats
  never carry money, and no currency symbol is assumed.
* Dates are ISO ``YYYY-MM-DD``; periods are ``YYYY-MM``.
* ``--as-of`` overrides the current date wherever a command depends
  on "today", for deterministic output.

The web UI token comes from an environment variable only (default
``PROPERTYDESK_TOKEN``, selectable with ``--token-env VAR``). It is
never accepted as a command-line value, where it would leak into
shell history and process listings. On a loopback bind with no token
in the environment, the web layer generates one and prints it once
to stderr; a non-loopback bind without a token fails closed.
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

from .errors import PropertyDeskError, ValidationError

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

_PROPERTY_KINDS = ("residential", "commercial", "mixed")
_PROPERTY_STATUSES = ("active", "archived")
_UNIT_STATUSES = ("vacant", "occupied", "maintenance")
_TENANT_STATUSES = ("active", "archived")
_LEASE_STATUSES = ("draft", "active", "ended", "terminated")
_PAYMENT_METHODS = ("bank", "cash", "card", "cheque", "other")
_PRIORITIES = ("low", "normal", "high", "urgent")
_MAINTENANCE_STATUSES = ("open", "in_progress", "resolved", "closed")
_EXPENSE_CATEGORIES = (
    "tax", "insurance", "utilities", "repairs", "management",
    "mortgage", "other",
)
_REPORT_KINDS = ("dashboard", "arrears", "expiring", "vacancy", "maintenance")
_CSV_ENTITIES = ("properties", "units", "tenants", "payments")
_DEFAULT_TOKEN_ENV = "PROPERTYDESK_TOKEN"


# ---------------------------------------------------------------------------
# Input parsing helpers
# ---------------------------------------------------------------------------

def _echo(value) -> str:
    """Truncated repr of user input for error messages.

    Uses the domain ``safe_repr`` so a huge int or a lone surrogate
    in the input cannot turn an error message into a crash.
    """
    from .domain import safe_repr

    return safe_repr(value)


def _one_line(value) -> str:
    """Escape user text so it cannot forge extra output lines.

    Newlines/tabs in stored text (e.g. notes) are shown as literal
    ``\\n``/``\\t`` escapes; other control or bidi/format characters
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
    ``monthly_rent=1200.00 monthly_rent_cents=120000``.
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


def _print_property(p) -> None:
    print(_kv([
        ("id", p.id), ("name", p.name), ("address", p.address),
        ("city", p.city), ("kind", p.kind), ("status", p.status),
        ("created_on", p.created_on),
    ]))


def _print_unit(u) -> None:
    print(_kv([
        ("id", u.id), ("property_id", u.property_id), ("label", u.label),
        ("bedrooms", u.bedrooms), ("bathrooms", u.bathrooms),
        ("area_sqm", u.area_sqm),
        ("monthly_rent_cents", u.monthly_rent_cents), ("status", u.status),
    ]))


def _print_tenant(t) -> None:
    print(_kv([
        ("id", t.id), ("name", t.name), ("email", t.email),
        ("phone", t.phone), ("status", t.status),
    ]))


def _print_lease(lease) -> None:
    print(_kv([
        ("id", lease.id), ("unit_id", lease.unit_id),
        ("tenant_id", lease.tenant_id), ("start_on", lease.start_on),
        ("end_on", lease.end_on),
        ("monthly_rent_cents", lease.monthly_rent_cents),
        ("deposit_cents", lease.deposit_cents),
        ("rent_due_day", lease.rent_due_day), ("status", lease.status),
    ]))


def _print_payment(p) -> None:
    print(_kv([
        ("id", p.id), ("lease_id", p.lease_id),
        ("amount_cents", p.amount_cents), ("paid_on", p.paid_on),
        ("period", p.period), ("method", p.method),
        ("reference", p.reference),
    ]))


def _print_maintenance(m) -> None:
    print(_kv([
        ("id", m.id), ("unit_id", m.unit_id), ("title", m.title),
        ("description", m.description), ("priority", m.priority),
        ("status", m.status), ("reported_on", m.reported_on),
        ("resolved_on", m.resolved_on), ("cost_cents", m.cost_cents),
        ("vendor", m.vendor),
    ]))


def _print_expense(e) -> None:
    print(_kv([
        ("id", e.id), ("property_id", e.property_id),
        ("unit_id", e.unit_id), ("category", e.category),
        ("amount_cents", e.amount_cents), ("incurred_on", e.incurred_on),
        ("vendor", e.vendor), ("note", e.note),
    ]))


def _print_rows(rows, empty_message: str) -> None:
    if not rows:
        print(empty_message)
    for row in rows:
        if isinstance(row, dict):
            print(_kv(sorted(row.items())))
        else:
            print(_one_line(row))


# ---------------------------------------------------------------------------
# Command handlers (each returns an exit code)
# ---------------------------------------------------------------------------

def _open(args):
    from .services import PropertyService
    from .store import Store

    store = Store(args.db)
    store.init_schema()
    return store, PropertyService(store)


def _cmd_init(args) -> int:
    store, _service = _open(args)
    try:
        print(f"Initialized PropertyDesk database at {_one_line(args.db)}")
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


def _cmd_property_add(args) -> int:
    store, service = _open(args)
    try:
        prop = service.create_property(
            name=args.name, address=args.address, city=args.city,
            kind=args.kind,
            created_on=_date_or_today(args.created_on, "created_on"),
        )
        _print_property(prop)
    finally:
        store.close()
    return 0


def _cmd_property_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_properties(status=args.status)
        if not rows:
            print("No properties.")
        for prop in rows:
            _print_property(prop)
    finally:
        store.close()
    return 0


def _cmd_unit_add(args) -> int:
    store, service = _open(args)
    try:
        unit = service.create_unit(
            property_id=args.property_id, label=args.label,
            bedrooms=args.bedrooms, bathrooms=args.bathrooms,
            area_sqm=args.area_sqm,
            monthly_rent_cents=args.monthly_rent_cents, status=args.status,
        )
        _print_unit(unit)
    finally:
        store.close()
    return 0


def _cmd_unit_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_units(
            property_id=args.property_id, status=args.status)
        if not rows:
            print("No units.")
        for unit in rows:
            _print_unit(unit)
    finally:
        store.close()
    return 0


def _cmd_tenant_add(args) -> int:
    store, service = _open(args)
    try:
        tenant = service.create_tenant(
            name=args.name, email=args.email, phone=args.phone)
        _print_tenant(tenant)
    finally:
        store.close()
    return 0


def _cmd_tenant_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_tenants(status=args.status)
        if not rows:
            print("No tenants.")
        for tenant in rows:
            _print_tenant(tenant)
    finally:
        store.close()
    return 0


def _cmd_lease_add(args) -> int:
    store, service = _open(args)
    try:
        lease = service.create_lease(
            unit_id=args.unit_id, tenant_id=args.tenant_id,
            start_on=args.start_on, end_on=args.end_on,
            monthly_rent_cents=args.monthly_rent_cents,
            deposit_cents=args.deposit_cents,
            rent_due_day=args.rent_due_day, activate=not args.draft,
        )
        _print_lease(lease)
    finally:
        store.close()
    return 0


def _cmd_lease_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_leases(
            unit_id=args.unit_id, tenant_id=args.tenant_id,
            status=args.status)
        if not rows:
            print("No leases.")
        for lease in rows:
            _print_lease(lease)
    finally:
        store.close()
    return 0


def _cmd_lease_activate(args) -> int:
    store, service = _open(args)
    try:
        _print_lease(service.activate_lease(args.id))
    finally:
        store.close()
    return 0


def _cmd_lease_end(args) -> int:
    store, service = _open(args)
    try:
        _print_lease(service.end_lease(args.id, terminated=args.terminated))
    finally:
        store.close()
    return 0


def _cmd_payment_add(args) -> int:
    store, service = _open(args)
    try:
        payment = service.record_payment(
            lease_id=args.lease_id, amount_cents=args.amount_cents,
            paid_on=args.paid_on, period=args.period, method=args.method,
            reference=args.reference,
        )
        _print_payment(payment)
    finally:
        store.close()
    return 0


def _cmd_payment_list(args) -> int:
    store, _service = _open(args)
    try:
        rows = store.list_payments(
            lease_id=args.lease_id, period=args.period)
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
        _print_dict(service.lease_balance(
            args.lease_id, _as_of_arg(args.as_of)))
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
            service.expiring_leases(
                _as_of_arg(args.as_of), within_days=args.within_days),
            "No leases expiring within the window.",
        )
    finally:
        store.close()
    return 0


def _cmd_vacancy(args) -> int:
    store, service = _open(args)
    try:
        _print_dict(service.vacancy())
    finally:
        store.close()
    return 0


def _cmd_maintenance_add(args) -> int:
    store, service = _open(args)
    try:
        req = service.report_maintenance(
            unit_id=args.unit_id, title=args.title,
            description=args.description, priority=args.priority,
            reported_on=_date_or_today(args.reported_on, "reported_on"),
            vendor=args.vendor,
        )
        _print_maintenance(req)
    finally:
        store.close()
    return 0


def _cmd_maintenance_list(args) -> int:
    store, service = _open(args)
    try:
        if args.open_only:
            rows = service.open_maintenance()
            if args.unit_id is not None:
                rows = [r for r in rows if r.unit_id == args.unit_id]
        else:
            rows = store.list_maintenance(
                unit_id=args.unit_id, status=args.status)
        if not rows:
            print("No maintenance requests.")
        for req in rows:
            _print_maintenance(req)
    finally:
        store.close()
    return 0


def _cmd_maintenance_resolve(args) -> int:
    store, service = _open(args)
    try:
        req = service.resolve_maintenance(
            args.id,
            resolved_on=_date_or_today(args.resolved_on, "resolved_on"),
            cost_cents=args.cost_cents, vendor=args.vendor,
        )
        _print_maintenance(req)
    finally:
        store.close()
    return 0


def _cmd_expense_add(args) -> int:
    store, service = _open(args)
    try:
        expense = service.record_expense(
            property_id=args.property_id, category=args.category,
            amount_cents=args.amount_cents,
            incurred_on=_date_or_today(args.incurred_on, "incurred_on"),
            unit_id=args.unit_id, vendor=args.vendor, note=args.note,
        )
        _print_expense(expense)
    finally:
        store.close()
    return 0


def _cmd_pnl(args) -> int:
    store, service = _open(args)
    try:
        _print_dict(service.property_pnl(
            args.property_id, args.from_period, args.to_period))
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
        elif args.kind == "vacancy":
            text = reports.vacancy_report(service)
        elif args.kind == "maintenance":
            text = reports.maintenance_report(service)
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
        # Exports contain tenant/payment data: create owner-only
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
        prog="propertydesk",
        # No option abbreviations: "--token <value>" must not be
        # silently read as "--token-env <value>".
        allow_abbrev=False,
        description=(
            "PropertyDesk Pro: rental property management for small "
            "landlords and managers (properties, units, tenants, "
            "leases, rent payments, arrears, maintenance, expenses, "
            "reports). Money flags are integer cents "
            "(--monthly-rent-cents 120000 means 1200.00); dates are "
            "YYYY-MM-DD; periods are YYYY-MM."
        ),
    )
    parser.add_argument(
        "--db", default="propertydesk.db",
        help="SQLite database path (default: propertydesk.db)",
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

    p = add("dashboard", _cmd_dashboard, "portfolio dashboard summary")
    as_of(p)

    p = add("property-add", _cmd_property_add, "add a property")
    p.add_argument("--name", required=True)
    p.add_argument("--address", required=True)
    p.add_argument("--city", required=True)
    p.add_argument("--kind", default="residential", choices=_PROPERTY_KINDS)
    p.add_argument("--created-on", default=None, metavar="YYYY-MM-DD",
                   help="default: today")

    p = add("property-list", _cmd_property_list, "list properties")
    p.add_argument("--status", default=None, choices=_PROPERTY_STATUSES)

    p = add("unit-add", _cmd_unit_add, "add a unit to a property")
    p.add_argument("--property-id", required=True, type=_int_arg)
    p.add_argument("--label", required=True, help="unit label, e.g. 1A")
    p.add_argument("--bedrooms", default=0, type=_int_arg)
    p.add_argument("--bathrooms", default=0, type=_int_arg)
    p.add_argument("--area-sqm", default=0, type=_int_arg)
    p.add_argument("--monthly-rent-cents", "--rent-cents", required=True,
                   type=_int_arg, dest="monthly_rent_cents",
                   help="asking rent in integer cents (120000 = 1200.00)")
    p.add_argument("--status", default="vacant", choices=_UNIT_STATUSES)

    p = add("unit-list", _cmd_unit_list, "list units")
    p.add_argument("--property-id", default=None, type=_int_arg)
    p.add_argument("--status", default=None, choices=_UNIT_STATUSES)

    p = add("tenant-add", _cmd_tenant_add, "add a tenant")
    p.add_argument("--name", required=True)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")

    p = add("tenant-list", _cmd_tenant_list, "list tenants")
    p.add_argument("--status", default=None, choices=_TENANT_STATUSES)

    p = add("lease-add", _cmd_lease_add,
            "add a lease (activates it unless --draft)")
    p.add_argument("--unit-id", required=True, type=_int_arg)
    p.add_argument("--tenant-id", required=True, type=_int_arg)
    p.add_argument("--start-on", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--end-on", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--monthly-rent-cents", "--rent-cents", required=True,
                   type=_int_arg, dest="monthly_rent_cents",
                   help="monthly rent in integer cents (120000 = 1200.00)")
    p.add_argument("--deposit-cents", default=0, type=_int_arg,
                   help="security deposit in integer cents")
    p.add_argument("--rent-due-day", default=1, type=_int_arg,
                   help="day of month rent is due, 1-28 (default: 1)")
    p.add_argument("--draft", action="store_true",
                   help="create as draft instead of activating")

    p = add("lease-list", _cmd_lease_list, "list leases")
    p.add_argument("--unit-id", default=None, type=_int_arg)
    p.add_argument("--tenant-id", default=None, type=_int_arg)
    p.add_argument("--status", default=None, choices=_LEASE_STATUSES)

    p = add("lease-activate", _cmd_lease_activate, "activate a draft lease")
    p.add_argument("id", type=_int_arg)

    p = add("lease-end", _cmd_lease_end, "end (or terminate) a lease")
    p.add_argument("id", type=_int_arg)
    p.add_argument("--terminated", action="store_true",
                   help="mark terminated instead of ended")

    p = add("payment-add", _cmd_payment_add, "record a rent payment")
    p.add_argument("--lease-id", required=True, type=_int_arg)
    p.add_argument("--amount-cents", required=True, type=_int_arg,
                   help="payment amount in integer cents (120000 = 1200.00)")
    p.add_argument("--paid-on", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--period", default=None, metavar="YYYY-MM",
                   help="rent period covered (default: month of --paid-on)")
    p.add_argument("--method", default="bank", choices=_PAYMENT_METHODS)
    p.add_argument("--reference", default="")

    p = add("payment-list", _cmd_payment_list, "list rent payments")
    p.add_argument("--lease-id", default=None, type=_int_arg)
    p.add_argument("--period", default=None, metavar="YYYY-MM")

    p = add("balance", _cmd_balance, "expected vs paid for one lease")
    p.add_argument("--lease-id", required=True, type=_int_arg)
    as_of(p)

    p = add("arrears", _cmd_arrears, "leases in arrears, largest first")
    as_of(p)

    p = add("expiring", _cmd_expiring, "active leases expiring soon")
    as_of(p)
    p.add_argument("--within-days", default=60, type=_int_arg)

    add("vacancy", _cmd_vacancy, "unit vacancy and rent totals")

    p = add("maintenance-add", _cmd_maintenance_add,
            "report a maintenance request")
    p.add_argument("--unit-id", required=True, type=_int_arg)
    p.add_argument("--title", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--priority", default="normal", choices=_PRIORITIES)
    p.add_argument("--reported-on", default=None, metavar="YYYY-MM-DD",
                   help="default: today")
    p.add_argument("--vendor", default="")

    p = add("maintenance-list", _cmd_maintenance_list,
            "list maintenance requests")
    p.add_argument("--unit-id", default=None, type=_int_arg)
    p.add_argument("--status", default=None, choices=_MAINTENANCE_STATUSES)
    p.add_argument("--open", action="store_true", dest="open_only",
                   help="only open/in-progress, urgent first")

    p = add("maintenance-resolve", _cmd_maintenance_resolve,
            "resolve a maintenance request")
    p.add_argument("id", type=_int_arg)
    p.add_argument("--resolved-on", default=None, metavar="YYYY-MM-DD",
                   help="default: today")
    p.add_argument("--cost-cents", default=0, type=_int_arg,
                   help="repair cost in integer cents")
    p.add_argument("--vendor", default=None)

    p = add("expense-add", _cmd_expense_add, "record a property expense")
    p.add_argument("--property-id", required=True, type=_int_arg)
    p.add_argument("--unit-id", default=None, type=_int_arg)
    p.add_argument("--category", required=True, choices=_EXPENSE_CATEGORIES)
    p.add_argument("--amount-cents", required=True, type=_int_arg,
                   help="expense amount in integer cents")
    p.add_argument("--incurred-on", default=None, metavar="YYYY-MM-DD",
                   help="default: today")
    p.add_argument("--vendor", default="")
    p.add_argument("--note", default="")

    p = add("pnl", _cmd_pnl, "profit and loss for one property")
    p.add_argument("--property-id", required=True, type=_int_arg)
    p.add_argument("--from", required=True, dest="from_period",
                   metavar="YYYY-MM")
    p.add_argument("--to", required=True, dest="to_period", metavar="YYYY-MM")

    p = add("report", _cmd_report, "print a Markdown report")
    p.add_argument("kind", choices=_REPORT_KINDS)
    as_of(p)
    p.add_argument("--within-days", default=60, type=_int_arg,
                   help="window for the expiring report")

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
    except PropertyDeskError as exc:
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
