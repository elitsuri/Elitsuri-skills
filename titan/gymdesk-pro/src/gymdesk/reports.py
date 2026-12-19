"""Markdown report builders for GymDesk Pro.

Each builder takes a :class:`~gymdesk.services.GymService` and
returns a Markdown string in English.  All user-controlled text
(member, plan and trainer names, session titles, rooms, references)
is escaped so it cannot break tables or inject Markdown structure:
backslashes, pipes, backticks, link/image syntax (``[ ] ( ) !``),
emphasis markers (``* _ ~``), raw-HTML angle brackets (``< >``),
``&`` (so HTML entities stay literal) and ``@`` (so email autolinks
stay inert) are escaped, the colon in ``://`` and the dot in
``www.`` are escaped so bare URLs do not autolink, newlines and tabs
collapse to spaces, and a leading ``#``, ``>`` or ``-`` is escaped.
User text therefore cannot render as a link, image, heading,
blockquote, list item, entity, or raw HTML.

Money is formatted with :func:`~gymdesk.domain.format_cents` (a
plain decimal such as ``123.45``, no currency-symbol assumption).
Every report states that it was generated locally; reports never
send data anywhere.

Only the Python standard library is used.
"""

from __future__ import annotations

import re

from .domain import format_cents, validate_date, validate_period
from .errors import ValidationError

__all__ = [
    "dashboard_report",
    "arrears_report",
    "expiring_report",
    "utilization_report",
    "inactive_report",
    "revenue_report",
    "member_report",
    "escape_md",
]

_FOOTER = (
    "_Report generated locally by GymDesk Pro; "
    "no data was sent anywhere._"
)


def escape_md(text) -> str:
    """Escape user-controlled text for safe inclusion in Markdown."""
    value = "" if text is None else str(text)
    # Lone surrogates cannot be encoded as UTF-8; render them as the
    # replacement character instead of crashing the report writer.
    value = "".join(
        "\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in value
    )
    value = value.replace("\\", "\\\\")
    for char in "|`[]()<>*_~!&@":
        value = value.replace(char, "\\" + char)
    value = value.replace("://", "\\://")
    value = re.sub(r"(?i)\b(www)\.", r"\1\\.", value)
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


def _safe_repr(value: object) -> str:
    try:
        text = repr(value)
    except Exception:  # pragma: no cover - defensive
        return f"<{type(value).__name__}>"
    return text[:117] + "..." if len(text) > 120 else text


def _check_date(value, field="as_of") -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string, got {_safe_repr(value)}"
        )
    return validate_date(value, field)


def _check_period(value, field) -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a YYYY-MM period string, "
            f"got {_safe_repr(value)}"
        )
    return validate_period(value)


def _table(headers: list, rows: list) -> list:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return lines


def _finish(lines: list) -> str:
    lines.extend(["", _FOOTER, ""])
    return "\n".join(lines)


def dashboard_report(service, as_of) -> str:
    """Headline numbers for one date."""
    as_of = _check_date(as_of)
    data = service.dashboard(as_of)
    counts = data.get("counts") or {}
    lines = [
        "# GymDesk Pro dashboard",
        "",
        f"As of: {as_of} (balances count payments paid on or before "
        "this date; check-ins count visits on or before this date; "
        "the subscription and booking lists are the full record)",
        "",
    ]
    rows = [
        ["Members", counts.get("members", "-")],
        ["Plans", counts.get("plans", "-")],
        ["Trainers", counts.get("trainers", "-")],
        ["Subscriptions (all)", counts.get("subscriptions", "-")],
        ["Active subscriptions", data["active_subscriptions"]],
        ["Frozen subscriptions", data["frozen_count"]],
        ["Expiring within 30 days", data["expiring_in_30_days"]],
        ["Subscriptions in arrears", data["arrears_count"]],
        ["Total arrears", format_cents(data["arrears_total_cents"])],
        ["Check-ins in the 7 days ending " + as_of,
         data["checkins_last_7_days"]],
        ["Class sessions on " + as_of, data["sessions_on_as_of"]],
        ["Waitlisted bookings", data["waitlisted_count"]],
    ]
    lines.extend(_table(["Metric", "Value"], rows))
    return _finish(lines)


def arrears_report(service, as_of) -> str:
    """Who owes money, largest arrears first."""
    as_of = _check_date(as_of)
    rows_data = service.arrears(as_of)
    lines = [
        "# Arrears report",
        "",
        f"As of: {as_of}. The full subscription price is due at the "
        "subscription start date; only payments made on or before "
        "the as-of date are counted.",
        "",
    ]
    if not rows_data:
        lines.append("No subscriptions are in arrears.")
        return _finish(lines)
    rows = [
        [
            row["subscription_id"],
            escape_md(row["member_name"]),
            escape_md(row["plan_name"]),
            row["status"],
            row["start_on"],
            row["end_on"],
            format_cents(row["price_cents"]),
            format_cents(row["paid_cents"]),
            format_cents(row["arrears_cents"]),
        ]
        for row in rows_data
    ]
    lines.extend(_table(
        ["Subscription", "Member", "Plan", "Status", "Start", "End",
         "Price", "Paid", "Arrears"],
        rows,
    ))
    total = sum(row["arrears_cents"] for row in rows_data)
    lines.extend([
        "",
        f"Total arrears: {format_cents(total)} "
        f"across {len(rows_data)} subscription(s).",
    ])
    return _finish(lines)


def expiring_report(service, as_of, within_days=30) -> str:
    """Active subscriptions ending soon (renewal call list)."""
    as_of = _check_date(as_of)
    rows_data = service.expiring(as_of, within_days=within_days)
    lines = [
        "# Expiring subscriptions report",
        "",
        f"As of: {as_of}. Active subscriptions ending within "
        f"{within_days} day(s), soonest first.",
        "",
    ]
    if not rows_data:
        lines.append("No active subscriptions expire in this window.")
        return _finish(lines)
    rows = [
        [
            row["subscription_id"],
            escape_md(row["member_name"]),
            escape_md(row["plan_name"]),
            row["start_on"],
            row["end_on"],
            row["days_left"],
            format_cents(row["price_cents"]),
        ]
        for row in rows_data
    ]
    lines.extend(_table(
        ["Subscription", "Member", "Plan", "Start", "End",
         "Days left", "Price"],
        rows,
    ))
    return _finish(lines)


def utilization_report(service, session_on=None) -> str:
    """Class fill rates, optionally for a single date."""
    if session_on is not None:
        session_on = _check_date(session_on, "session_on")
    rows_data = service.class_utilization(session_on=session_on)
    lines = [
        "# Class utilization report",
        "",
        ("Sessions on: " + session_on) if session_on
        else "All sessions, by date and start time.",
        "",
        "Fill % counts booked plus attended seats against capacity.",
        "",
    ]
    if not rows_data:
        lines.append("No class sessions found.")
        return _finish(lines)
    rows = [
        [
            row["session_id"],
            escape_md(row["title"]),
            row["session_on"],
            row["start_time"],
            escape_md(row["room"]),
            row["capacity"],
            row["booked"],
            row["attended"],
            row["waitlisted"],
            row["no_show"],
            f"{row['fill_pct']:.1f}%",
        ]
        for row in rows_data
    ]
    lines.extend(_table(
        ["Session", "Title", "Date", "Start", "Room", "Capacity",
         "Booked", "Attended", "Waitlisted", "No-show", "Fill %"],
        rows,
    ))
    return _finish(lines)


def inactive_report(service, as_of, days=30) -> str:
    """Paying members who have not checked in recently."""
    as_of = _check_date(as_of)
    rows_data = service.inactive_members(as_of, days=days)
    lines = [
        "# Inactive members report",
        "",
        f"As of: {as_of}. Active members with a subscription "
        f"covering this date but no check-in in the last {days} "
        "day(s). Retention call list.",
        "",
    ]
    if not rows_data:
        lines.append("Every covered member has checked in recently.")
        return _finish(lines)
    rows = [
        [
            row["member_id"],
            escape_md(row["member_name"]),
            escape_md(row["plan_name"]),
            row["end_on"],
            row["last_checkin_on"] or "never",
            row["days_since_last_checkin"]
            if row["days_since_last_checkin"] is not None else "-",
        ]
        for row in rows_data
    ]
    lines.extend(_table(
        ["Member ID", "Member", "Plan", "Subscription ends",
         "Last check-in", "Days since"],
        rows,
    ))
    return _finish(lines)


def revenue_report(service, start_period, end_period) -> str:
    """Collected vs contracted money by month."""
    start_period = _check_period(start_period, "start_period")
    end_period = _check_period(end_period, "end_period")
    data = service.revenue(start_period, end_period)
    lines = [
        "# Revenue report",
        "",
        f"Periods: {start_period} to {end_period}. Collected counts "
        "payments in the month they were paid; contracted counts "
        "subscriptions in the month they started, at their price "
        "snapshot.",
        "",
    ]
    rows = [
        [
            row["period"],
            format_cents(row["collected_cents"]),
            row["payment_count"],
            row["subscriptions_started"],
            format_cents(row["contracted_cents"]),
        ]
        for row in data["by_period"]
    ]
    lines.extend(_table(
        ["Period", "Collected", "Payments",
         "Subscriptions started", "Contracted"],
        rows,
    ))
    lines.extend([
        "",
        f"Total collected: {format_cents(data['collected_cents'])} "
        f"from {data['payment_count']} payment(s). "
        f"Total contracted: {format_cents(data['contracted_cents'])} "
        f"from {data['subscriptions_started']} subscription(s) "
        "started.",
    ])
    return _finish(lines)


def member_report(service, member_id, as_of) -> str:
    """One member: profile, subscriptions, balances, activity.

    As-of semantics: balances count only payments with
    ``paid_on <= as_of`` and the activity section counts only
    check-ins with ``checked_on <= as_of``, so a payment or visit
    after the report date never leaks into an earlier snapshot.
    The subscription and booking lists themselves are the member's
    full record (labelled as such in the report).
    """
    as_of = _check_date(as_of)
    if type(member_id) is not int or member_id <= 0:
        raise ValidationError(
            f"member_id must be a positive integer, "
            f"got {_safe_repr(member_id)}"
        )
    store = service.store
    member = store.get_member(member_id)
    lines = [
        f"# Member report: {escape_md(member.name)}",
        "",
        f"As of: {as_of} (balances count payments paid on or before "
        "this date; check-ins count visits on or before this date; "
        "the subscription and booking lists are the full record)",
        "",
        f"- Member ID: {member.id}",
        f"- Status: {member.status}",
        f"- Joined: {member.joined_on}",
        f"- Email: {escape_md(member.email) if member.email else '-'}",
        f"- Phone: {escape_md(member.phone) if member.phone else '-'}",
        "",
        "## Subscriptions",
        "",
    ]
    subscriptions = sorted(
        store.list_subscriptions(member_id=member_id),
        key=lambda s: (s.start_on, s.id),
    )
    if not subscriptions:
        lines.append("No subscriptions.")
    else:
        rows = []
        for sub in subscriptions:
            plan = store.get_plan(sub.plan_id)
            balance = service.subscription_balance(sub.id, as_of=as_of)
            rows.append([
                sub.id,
                escape_md(plan.name),
                sub.start_on,
                sub.end_on,
                sub.status,
                sub.frozen_days_total,
                format_cents(balance["price_cents"]),
                format_cents(balance["paid_cents"]),
                format_cents(balance["arrears_cents"]),
            ])
        lines.extend(_table(
            ["Subscription", "Plan", "Start", "End", "Status",
             "Frozen days", "Price", "Paid", "Arrears"],
            rows,
        ))
    checkins = sorted(
        (c for c in store.list_checkins(member_id=member_id)
         if c.checked_on <= as_of),
        key=lambda c: (c.checked_on, c.id),
    )
    bookings = store.list_bookings(member_id=member_id)
    booking_counts = {}
    for booking in bookings:
        booking_counts[booking.status] = (
            booking_counts.get(booking.status, 0) + 1
        )
    lines.extend(["", "## Activity", ""])
    lines.append(f"- Total check-ins: {len(checkins)}")
    lines.append(
        "- Last check-in: "
        + (checkins[-1].checked_on if checkins else "never")
    )
    if booking_counts:
        summary = ", ".join(
            f"{status}: {booking_counts[status]}"
            for status in sorted(booking_counts)
        )
        lines.append(f"- Class bookings by status: {summary}")
    else:
        lines.append("- Class bookings: none")
    return _finish(lines)
