"""Markdown report builders for BookDesk Pro.

Each builder takes a :class:`~bookdesk.services.BookDeskService` and
returns a Markdown string.  All user-controlled text (names, notes,
contact details) is escaped so it cannot break tables or inject
Markdown structure: pipes, backticks, backslashes, link/image
syntax (``[ ] ( ) !``), emphasis/strikethrough markers (``* _ ~``),
and raw-HTML angle brackets (``< >``) are escaped, newlines collapse
to spaces, and a leading ``#``, ``>``, or ``-`` is escaped.  User
text therefore cannot render as a link, image, or raw HTML.  Money
is formatted as a plain decimal from integer cents (for example
``123.45``), with no currency-symbol assumption.

Only the Python standard library is used.
"""

from __future__ import annotations

from .domain import format_minutes, validate_date
from .errors import ValidationError

__all__ = [
    "dashboard_md",
    "day_schedule_md",
    "utilization_md",
    "customer_statement_md",
    "waitlist_md",
    "format_money",
    "escape_md",
]


def escape_md(text) -> str:
    """Escape user-controlled text for safe inclusion in Markdown."""
    value = "" if text is None else str(text)
    value = value.replace("\\", "\\\\")
    for char in "|`[]()<>*_~!":
        value = value.replace(char, "\\" + char)
    value = (
        value.replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
        .replace("\t", " ")
    )
    stripped = value.lstrip(" ")
    if stripped[:1] in ("#", ">", "-"):
        indent = value[: len(value) - len(stripped)]
        value = indent + "\\" + stripped
    return value


def format_money(cents) -> str:
    """Format integer cents as a plain decimal string, e.g. ``-1.23``."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError(
            f"cents must be an integer, got {cents!r}"
        )
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


def _check_date(value, field="date") -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string, got {value!r}"
        )
    return validate_date(value)


def _name_lookup(rows):
    return {row.id: row.name for row in rows}


def dashboard_md(service, today) -> str:
    """Headline dashboard figures as a Markdown table."""
    day = _check_date(today, "today")
    data = service.dashboard(day)
    lines = [
        f"# BookDesk Pro dashboard - {day}",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Customers | {data['customers']} |",
        f"| Services | {data['services']} |",
        f"| Resources | {data['resources']} |",
        f"| Bookings (all time) | {data['bookings']} |",
        f"| Bookings today | {data['bookings_today']} |",
        f"| Upcoming (7 days) | {data['upcoming_7d']} |",
        f"| Waitlist waiting | {data['waitlist_waiting']} |",
        "| Completed revenue | "
        f"{format_money(data['revenue_completed_cents'])} |",
        f"| No-show rate | {data['no_show_rate'] * 100:.1f}% |",
        "",
    ]
    return "\n".join(lines)


def day_schedule_md(service, date) -> str:
    """All bookings on one date (every status), in start order."""
    day = _check_date(date)
    store = service.store
    bookings = store.list_bookings(date=day)
    customers = _name_lookup(store.list_customers())
    services = _name_lookup(store.list_services())
    resources = _name_lookup(store.list_resources())

    lines = [f"# Schedule - {day}", ""]
    if not bookings:
        lines += ["No bookings on this date.", ""]
        return "\n".join(lines)
    lines += [
        "| Time | Customer | Service | Resource | Status | Price |",
        "| --- | --- | --- | --- | --- | ---: |",
    ]
    for booking in bookings:
        lines.append(
            f"| {format_minutes(booking.start_minute)}-"
            f"{format_minutes(booking.end_minute)} "
            f"| {escape_md(customers.get(booking.customer_id, '?'))} "
            f"| {escape_md(services.get(booking.service_id, '?'))} "
            f"| {escape_md(resources.get(booking.resource_id, '?'))} "
            f"| {booking.status} "
            f"| {format_money(booking.price_cents)} |"
        )
    lines.append("")
    return "\n".join(lines)


def utilization_md(service, start, end) -> str:
    """Per-resource utilization over an inclusive date range."""
    first = _check_date(start, "start")
    last = _check_date(end, "end")
    rows = service.utilization(first, last)
    lines = [
        f"# Utilization - {first} to {last}",
        "",
    ]
    if not rows:
        lines += ["No resources.", ""]
        return "\n".join(lines)
    lines += [
        "| Resource | Working minutes | Booked minutes | "
        "Utilization | Revenue | Bookings |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        lines.append(
            f"| {escape_md(row['name'])} "
            f"| {row['working_minutes']} "
            f"| {row['booked_minutes']} "
            f"| {row['utilization'] * 100:.1f}% "
            f"| {format_money(row['revenue_cents'])} "
            f"| {row['bookings']} |"
        )
    lines.append("")
    return "\n".join(lines)


def customer_statement_md(service, customer_id) -> str:
    """One customer's bookings, ledger, and balance owed."""
    if (
        isinstance(customer_id, bool)
        or not isinstance(customer_id, int)
        or customer_id <= 0
    ):
        raise ValidationError(
            f"customer_id must be a positive integer, got {customer_id!r}"
        )
    store = service.store
    customer = store.get_customer(customer_id)  # NotFoundError if absent
    balance = service.customer_balance(customer_id)
    bookings = store.list_bookings(customer_id=customer_id)
    ledger = store.list_ledger(customer_id=customer_id)
    services = _name_lookup(store.list_services())
    resources = _name_lookup(store.list_resources())

    lines = [
        f"# Statement - {escape_md(customer.name)}",
        "",
    ]
    if customer.email:
        lines.append(f"- Email: {escape_md(customer.email)}")
    if customer.phone:
        lines.append(f"- Phone: {escape_md(customer.phone)}")
    if balance >= 0:
        lines.append(f"- Balance owed: {format_money(balance)}")
    else:
        lines.append(
            f"- Balance owed: {format_money(balance)} "
            f"(credit of {format_money(-balance)})"
        )
    lines.append("")

    lines += ["## Bookings", ""]
    if not bookings:
        lines += ["No bookings.", ""]
    else:
        lines += [
            "| Date | Time | Service | Resource | Status | Price |",
            "| --- | --- | --- | --- | --- | ---: |",
        ]
        for booking in bookings:
            lines.append(
                f"| {booking.date} "
                f"| {format_minutes(booking.start_minute)}-"
                f"{format_minutes(booking.end_minute)} "
                f"| {escape_md(services.get(booking.service_id, '?'))} "
                f"| {escape_md(resources.get(booking.resource_id, '?'))} "
                f"| {booking.status} "
                f"| {format_money(booking.price_cents)} |"
            )
        lines.append("")

    lines += ["## Ledger", ""]
    if not ledger:
        lines += ["No ledger entries.", ""]
    else:
        lines += [
            "| Entry | Kind | Amount | Booking | Note |",
            "| ---: | --- | ---: | ---: | --- |",
        ]
        for entry in ledger:
            booking_ref = (
                str(entry.booking_id)
                if entry.booking_id is not None else "-"
            )
            lines.append(
                f"| {entry.id} "
                f"| {entry.kind} "
                f"| {format_money(entry.amount_cents)} "
                f"| {booking_ref} "
                f"| {escape_md(entry.note)} |"
            )
        lines.append("")
    return "\n".join(lines)


def waitlist_md(service) -> str:
    """Currently waiting entries, earliest date and window first."""
    store = service.store
    entries = store.list_waitlist(status="waiting")
    entries.sort(
        key=lambda e: (e.date, e.earliest_minute, e.created_at or "", e.id)
    )
    customers = _name_lookup(store.list_customers())
    services = _name_lookup(store.list_services())
    resources = _name_lookup(store.list_resources())

    lines = ["# Waitlist", ""]
    if not entries:
        lines += ["No one is waiting.", ""]
        return "\n".join(lines)
    lines += [
        "| Date | Start window | Customer | Service | Resource |",
        "| --- | --- | --- | --- | --- |",
    ]
    for entry in entries:
        resource_name = (
            "Any" if entry.resource_id is None
            else resources.get(entry.resource_id, "?")
        )
        lines.append(
            f"| {entry.date} "
            f"| {format_minutes(entry.earliest_minute)}-"
            f"{format_minutes(entry.latest_minute)} "
            f"| {escape_md(customers.get(entry.customer_id, '?'))} "
            f"| {escape_md(services.get(entry.service_id, '?'))} "
            f"| {escape_md(resource_name)} |"
        )
    lines.append("")
    return "\n".join(lines)
