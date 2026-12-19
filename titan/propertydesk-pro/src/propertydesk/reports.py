"""Markdown report builders for PropertyDesk Pro.

Each builder takes a :class:`~propertydesk.services.PropertyService`
and returns a Markdown string.  All user-controlled text (property
names, unit labels, tenant names, titles, vendors, notes) is escaped
so it cannot break tables or inject Markdown structure: backslashes,
pipes, backticks, link/image syntax (``[ ] ( ) !``),
emphasis/strikethrough markers (``* _ ~``), raw-HTML angle brackets
(``< >``), ``&`` (so HTML entities stay literal) and ``@`` (so email
autolinks stay inert) are escaped, the colon in ``://`` and the dot
in ``www.`` are escaped so bare URLs do not autolink, newlines and
tabs collapse to spaces, and a leading ``#``, ``>``, or ``-`` is
escaped.  User text therefore cannot render as a link, image,
heading, blockquote, list item, entity, or raw HTML.

Money is formatted with :func:`~propertydesk.domain.format_cents`
(a plain decimal such as ``123.45``, no currency-symbol assumption).
Every report states that it was generated locally; reports never
send data anywhere.

Only the Python standard library is used.
"""

from __future__ import annotations

import re

from .domain import (
    format_cents,
    safe_repr,
    validate_date,
    validate_period,
)
from .errors import ValidationError

__all__ = [
    "dashboard_report",
    "arrears_report",
    "expiring_report",
    "vacancy_report",
    "maintenance_report",
    "pnl_report",
    "lease_report",
    "escape_md",
]

_FOOTER = (
    "_Report generated locally by PropertyDesk Pro; "
    "no data was sent anywhere._"
)


def escape_md(text) -> str:
    """Escape user-controlled text for safe inclusion in Markdown.

    Beyond structural characters, ``&`` is escaped so entities such
    as ``&amp;`` render literally, ``@`` so email addresses do not
    autolink, and the ``://`` colon / ``www.`` dot so bare URLs do
    not autolink in GitHub-flavoured Markdown.
    """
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


def _repr(value) -> str:
    # safe_repr never raises on huge ints (bare repr would leak
    # ValueError past Python's int-to-string limit).
    return safe_repr(value)


def _check_date(value, field="as_of") -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string, got {_repr(value)}"
        )
    return validate_date(value, field)


def _check_period(value, field) -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a YYYY-MM period string, got {_repr(value)}"
        )
    return validate_period(value, field)


def _check_id(value, field) -> int:
    if type(value) is not int or value <= 0 or value > 2**63 - 1:
        raise ValidationError(
            f"{field} must be a positive integer, got {_repr(value)}"
        )
    return value


def _check_within_days(value) -> int:
    if type(value) is not int or value < 0 or value > 3650:
        raise ValidationError(
            f"within_days must be an integer between 0 and 3650, "
            f"got {_repr(value)}"
        )
    return value


def _cell(value) -> str:
    """Table cell for an optional value: ``-`` when unset."""
    return "-" if value is None or value == "" else str(value)


def _finish(lines) -> str:
    lines += ["", _FOOTER, ""]
    return "\n".join(lines)


def dashboard_report(service, as_of) -> str:
    """Headline dashboard figures as a Markdown table."""
    day = _check_date(as_of)
    data = service.dashboard(day)
    vacancy = data["vacancy"]
    lines = [
        f"# PropertyDesk Pro dashboard - {day}",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
    ]
    for key in sorted(data["counts"]):
        label = escape_md(str(key).replace("_", " ").capitalize())
        lines.append(f"| Records: {label} | {data['counts'][key]} |")
    lines += [
        f"| Units total | {vacancy['total_units']} |",
        f"| Units vacant | {vacancy['vacant_units']} |",
        f"| Units occupied | {vacancy['occupied_units']} |",
        f"| Units in maintenance | {vacancy['maintenance_units']} |",
        f"| Vacancy rate | {vacancy['vacancy_rate_pct']:.1f}% |",
        "| Potential monthly rent | "
        f"{format_cents(vacancy['potential_monthly_rent_cents'])} |",
        "| Contracted monthly rent | "
        f"{format_cents(data['contracted_monthly_rent_cents'])} |",
        f"| Deposits held (active leases) | "
        f"{format_cents(data['deposits_held_cents'])} |",
        f"| Leases in arrears | {data['arrears_count']} |",
        f"| Total arrears | {format_cents(data['arrears_total_cents'])} |",
        f"| Leases expiring within 60 days | {data['expiring_count']} |",
        f"| Open maintenance requests | "
        f"{data['open_maintenance_count']} |",
        f"| Urgent open maintenance requests | "
        f"{data['urgent_maintenance_count']} |",
    ]
    return _finish(lines)


def arrears_report(service, as_of) -> str:
    """Leases in arrears as of a date, largest arrears first."""
    day = _check_date(as_of)
    rows = service.arrears(day)
    lines = [f"# Rent arrears - {day}", ""]
    if not rows:
        lines.append("No leases are in arrears.")
        return _finish(lines)
    total = sum(row["arrears_cents"] for row in rows)
    lines += [
        "| Lease | Unit | Tenant | Status | Periods due | Expected | "
        "Paid | Arrears |",
        "| ---: | --- | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        lines.append(
            f"| {row['lease_id']} "
            f"| {escape_md(row['unit_label'])} "
            f"| {escape_md(row['tenant_name'])} "
            f"| {escape_md(row['status'])} "
            f"| {row['periods_due']} "
            f"| {format_cents(row['expected_cents'])} "
            f"| {format_cents(row['paid_cents'])} "
            f"| {format_cents(row['arrears_cents'])} |"
        )
    lines.append(
        f"| **Total** | | | | | | | **{format_cents(total)}** |"
    )
    return _finish(lines)


def expiring_report(service, as_of, within_days=60) -> str:
    """Active leases expiring within the given window."""
    day = _check_date(as_of)
    within_days = _check_within_days(within_days)
    rows = service.expiring_leases(day, within_days)
    lines = [
        f"# Leases expiring within {within_days} days - {day}",
        "",
    ]
    if not rows:
        lines.append(
            f"No active leases expire within {within_days} days."
        )
        return _finish(lines)
    lines += [
        "| Lease | Unit | Tenant | Start | End | Days left | "
        "Monthly rent | Deposit |",
        "| ---: | --- | --- | --- | --- | ---: | ---: | ---: |",
    ]
    for row in rows:
        lines.append(
            f"| {row['lease_id']} "
            f"| {escape_md(row['unit_label'])} "
            f"| {escape_md(row['tenant_name'])} "
            f"| {row['start_on']} "
            f"| {row['end_on']} "
            f"| {row['days_left']} "
            f"| {format_cents(row['monthly_rent_cents'])} "
            f"| {format_cents(row['deposit_cents'])} |"
        )
    return _finish(lines)


def vacancy_report(service) -> str:
    """Unit occupancy and rent potential vs contracted rent."""
    data = service.vacancy()
    lines = [
        "# Vacancy report",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Units total | {data['total_units']} |",
        f"| Units vacant | {data['vacant_units']} |",
        f"| Units occupied | {data['occupied_units']} |",
        f"| Units in maintenance | {data['maintenance_units']} |",
        f"| Vacancy rate | {data['vacancy_rate_pct']:.1f}% |",
        "| Potential monthly rent | "
        f"{format_cents(data['potential_monthly_rent_cents'])} |",
        "| Contracted monthly rent | "
        f"{format_cents(data['contracted_monthly_rent_cents'])} |",
    ]
    vacant_units = [
        unit for unit in service.store.list_units() if unit.status == "vacant"
    ]
    if vacant_units:
        properties = {
            prop.id: prop for prop in service.store.list_properties()
        }
        lines += [
            "",
            "## Vacant units",
            "",
            "| Unit | Property | Monthly rent |",
            "| --- | --- | ---: |",
        ]
        for unit in vacant_units:
            prop = properties.get(unit.property_id)
            lines.append(
                f"| {escape_md(unit.label)} "
                f"| {escape_md(prop.name if prop else '')} "
                f"| {format_cents(unit.monthly_rent_cents)} |"
            )
    return _finish(lines)


def maintenance_report(service) -> str:
    """Open maintenance requests, urgent first."""
    rows = service.open_maintenance()
    lines = ["# Open maintenance requests", ""]
    if not rows:
        lines.append("No open maintenance requests.")
        return _finish(lines)
    units = {unit.id: unit for unit in service.store.list_units()}
    lines += [
        "| Request | Unit | Title | Priority | Status | Reported | "
        "Vendor |",
        "| ---: | --- | --- | --- | --- | --- | --- |",
    ]
    for req in rows:
        unit = units.get(req.unit_id)
        lines.append(
            f"| {req.id} "
            f"| {escape_md(unit.label if unit else '')} "
            f"| {escape_md(req.title)} "
            f"| {escape_md(req.priority)} "
            f"| {escape_md(req.status)} "
            f"| {req.reported_on} "
            f"| {escape_md(req.vendor)} |"
        )
    return _finish(lines)


def pnl_report(service, property_id, start_period, end_period) -> str:
    """Per-property profit and loss for an inclusive period range."""
    _check_id(property_id, "property_id")
    start_period = _check_period(start_period, "start_period")
    end_period = _check_period(end_period, "end_period")
    prop = service.store.get_property(property_id)  # NotFoundError if absent
    data = service.property_pnl(property_id, start_period, end_period)
    lines = [
        f"# Profit and loss - {escape_md(prop.name)}",
        "",
        f"Periods {start_period} to {end_period} (inclusive).",
        "",
        "| Item | Amount |",
        "| --- | ---: |",
        f"| Rent collected | {format_cents(data['rent_collected_cents'])} |",
        f"| Expenses | {format_cents(data['expenses_cents'])} |",
        "| Maintenance costs | "
        f"{format_cents(data['maintenance_cost_cents'])} |",
        f"| **Net** | **{format_cents(data['net_cents'])}** |",
    ]
    return _finish(lines)


def lease_report(service, lease_id, as_of) -> str:
    """Full per-lease report: parties, balance, schedule, payments."""
    _check_id(lease_id, "lease_id")
    day = _check_date(as_of)
    store = service.store
    lease = store.get_lease(lease_id)  # NotFoundError if absent
    unit = store.get_unit(lease.unit_id)
    tenant = store.get_tenant(lease.tenant_id)
    prop = store.get_property(unit.property_id)
    balance = service.lease_balance(lease_id, day)
    schedule = service.rent_schedule(lease_id)
    payments = sorted(
        store.list_payments(lease_id=lease_id),
        key=lambda payment: (payment.paid_on, payment.id),
    )
    lines = [
        f"# Lease {lease.id} - {escape_md(unit.label)} "
        f"({escape_md(prop.name)})",
        "",
        f"- Tenant: {escape_md(tenant.name)}",
        f"- Property: {escape_md(prop.name)}, {escape_md(prop.city)}",
        f"- Unit: {escape_md(unit.label)}",
        f"- Status: {escape_md(lease.status)}",
        f"- Term: {lease.start_on} to {lease.end_on}",
        f"- Monthly rent: {format_cents(lease.monthly_rent_cents)}",
        f"- Deposit: {format_cents(lease.deposit_cents)}",
        f"- Rent due day: {lease.rent_due_day}",
        "",
        f"## Balance as of {day}",
        "",
        "| Item | Amount |",
        "| --- | ---: |",
        f"| Expected (periods due: {balance['periods_due']}) | "
        f"{format_cents(balance['expected_cents'])} |",
        f"| Paid | {format_cents(balance['paid_cents'])} |",
        f"| Balance (positive = credit) | "
        f"{format_cents(balance['balance_cents'])} |",
        f"| Arrears | {format_cents(balance['arrears_cents'])} |",
        "",
        "## Rent schedule",
        "",
        "Partial first/last months are charged in full (no proration).",
        "",
        "| Period | Due on | Amount |",
        "| --- | --- | ---: |",
    ]
    for row in schedule:
        lines.append(
            f"| {row['period']} | {row['due_on']} | "
            f"{format_cents(row['amount_cents'])} |"
        )
    lines += ["", "## Payments", ""]
    if not payments:
        lines.append("No payments recorded.")
    else:
        lines += [
            "| Paid on | Period | Amount | Method | Reference |",
            "| --- | --- | ---: | --- | --- |",
        ]
        for payment in payments:
            lines.append(
                f"| {payment.paid_on} "
                f"| {payment.period} "
                f"| {format_cents(payment.amount_cents)} "
                f"| {escape_md(payment.method)} "
                f"| {escape_md(payment.reference)} |"
            )
    return _finish(lines)
