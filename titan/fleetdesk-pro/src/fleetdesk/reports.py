"""Markdown report builders for FleetDesk Pro.

Each builder takes a :class:`~fleetdesk.services.FleetDeskService`
and returns a Markdown string.  All user-controlled text (plates,
makes, models, driver names, vendors, notes) is escaped so it cannot
break tables or inject Markdown structure: backslashes, pipes,
backticks, link/image syntax (``[ ] ( ) !``), emphasis/strikethrough
markers (``* _ ~``), raw-HTML angle brackets (``< >``), ``&`` (so
HTML entities stay literal) and ``@`` (so email autolinks stay
inert) are escaped, the colon in ``://`` and the dot in ``www.``
are escaped so bare URLs do not autolink, newlines and tabs
collapse to spaces, and a leading ``#``, ``>``, or ``-`` is
escaped.  User text therefore cannot render as a link, image,
heading, blockquote, list item, entity, or raw HTML.

Money is formatted with :func:`~fleetdesk.domain.format_cents` (a
plain decimal such as ``123.45``, no currency-symbol assumption) and
fuel volumes with :func:`~fleetdesk.domain.format_litres`.  Every
report states that it was generated locally; reports never send data
anywhere.

Only the Python standard library is used.
"""

from __future__ import annotations

import re

from .domain import format_cents, format_litres, safe_repr, validate_date
from .errors import ValidationError

__all__ = [
    "dashboard_report",
    "due_report_md",
    "vehicle_report",
    "fleet_costs_report",
    "licence_report",
    "escape_md",
]

_FOOTER = "_Report generated locally by FleetDesk Pro; no data was sent anywhere._"


def escape_md(text) -> str:
    """Escape user-controlled text for safe inclusion in Markdown.

    Beyond structural characters, ``&`` is escaped so entities such
    as ``&amp;`` render literally, ``@`` so email addresses do not
    autolink, and the ``://`` colon / ``www.`` dot so bare URLs do
    not autolink in GitHub-flavoured Markdown.
    """
    value = "" if text is None else str(text)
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


def _check_date(value, field="date") -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string, got {safe_repr(value)}"
        )
    return validate_date(value)


def _check_optional_date(value, field) -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string or empty, got {safe_repr(value)}"
        )
    return validate_date(value) if value else ""


def _check_id(value, field) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(
            f"{field} must be a positive integer, got {safe_repr(value)}"
        )
    return value


def _cell(value) -> str:
    """Table cell for an optional number: ``-`` when unset."""
    return "-" if value is None or value == "" else str(value)


def _finish(lines) -> str:
    lines += ["", _FOOTER, ""]
    return "\n".join(lines)


def dashboard_report(service, today) -> str:
    """Headline dashboard figures as a Markdown table."""
    day = _check_date(today, "today")
    data = service.dashboard(day)
    counts = data["counts"]
    lines = [
        f"# FleetDesk Pro dashboard - {day}",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Vehicles | {counts['vehicles']} |",
        f"| Vehicles active | {counts['vehicles_active']} |",
        f"| Vehicles in maintenance | {data['vehicles_in_maintenance']} |",
        f"| Drivers | {counts['drivers']} |",
        f"| Drivers active | {counts['drivers_active']} |",
        f"| Open assignments | {counts['assignments_open']} |",
        f"| Active maintenance plans | {counts['plans_active']} |",
        f"| Overdue plans | {data['overdue_plans']} |",
        f"| Plans due soon | {data['due_soon_plans']} |",
        f"| Licence alerts (60 days) | {data['licence_alerts']} |",
        f"| Total fuel cost | {format_cents(data['total_fuel_cents'])} |",
        "| Total maintenance cost | "
        f"{format_cents(data['total_maintenance_cents'])} |",
        f"| Total expenses | {format_cents(data['total_expenses_cents'])} |",
    ]
    return _finish(lines)


def due_report_md(service, today) -> str:
    """Maintenance plans by urgency (overdue first) as a table."""
    day = _check_date(today, "today")
    rows = service.due_report(day)
    lines = [f"# Maintenance due report - {day}", ""]
    if not rows:
        lines.append("No active maintenance plans on non-retired vehicles.")
        return _finish(lines)
    lines += [
        "| Plate | Plan | Status | Due date | Due km | Days left | Km left |",
        "| --- | --- | --- | --- | ---: | ---: | ---: |",
    ]
    for row in rows:
        lines.append(
            f"| {escape_md(row['plate'])} "
            f"| {escape_md(row['kind'])} "
            f"| {row['status']} "
            f"| {_cell(row['due_date'])} "
            f"| {_cell(row['due_km'])} "
            f"| {_cell(row['days_left'])} "
            f"| {_cell(row['km_left'])} |"
        )
    return _finish(lines)


def licence_report(service, today) -> str:
    """Licence-expiry alerts (expired or expiring within 60 days)."""
    day = _check_date(today, "today")
    rows = service.licence_alerts(day)
    lines = [f"# Driving licence alerts - {day}", ""]
    if not rows:
        lines.append(
            "No active driver licences expired or expiring within "
            "60 days."
        )
        return _finish(lines)
    lines += [
        "Expired or expiring within 60 days; negative days left "
        "means already expired.",
        "",
        "| Driver | Licence number | Category | Expiry | Days left |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for row in rows:
        lines.append(
            f"| {escape_md(row['name'])} "
            f"| {escape_md(row['licence_number'])} "
            f"| {escape_md(row['licence_category'])} "
            f"| {row['licence_expiry']} "
            f"| {row['days_left']} |"
        )
    return _finish(lines)


def vehicle_report(service, vehicle_id, today) -> str:
    """Full per-vehicle report: details, plans, costs, and history."""
    _check_id(vehicle_id, "vehicle_id")
    day = _check_date(today, "today")
    store = service.store
    vehicle = store.get_vehicle(vehicle_id)  # NotFoundError if absent
    costs = service.vehicle_costs(vehicle_id)
    efficiency = service.fuel_efficiency(vehicle_id)
    drivers = {d.id: d.name for d in store.list_drivers()}
    assignments = store.list_assignments(vehicle_id=vehicle_id)
    plans = store.list_plans(vehicle_id=vehicle_id)
    fuel = sorted(
        store.list_fuel(vehicle_id=vehicle_id),
        key=lambda log: (log.date, log.odometer_km, log.id),
    )
    maintenance = sorted(
        store.list_maintenance(vehicle_id=vehicle_id),
        key=lambda record: (record.date, record.odometer_km, record.id),
    )
    expenses = sorted(
        store.list_expenses(vehicle_id=vehicle_id),
        key=lambda expense: (expense.date, expense.id),
    )

    lines = [
        f"# Vehicle {escape_md(vehicle.plate)} - "
        f"{escape_md(vehicle.make)} {escape_md(vehicle.model)}",
        "",
        f"- Plate: {escape_md(vehicle.plate)}",
        f"- Make/model: {escape_md(vehicle.make)} "
        f"{escape_md(vehicle.model)} ({vehicle.year})",
        f"- Fuel type: {escape_md(vehicle.fuel_type)}",
        f"- Status: {escape_md(vehicle.status)}",
        f"- Odometer: {vehicle.odometer_km} km",
    ]
    if vehicle.purchase_date:
        lines.append(f"- Purchase date: {vehicle.purchase_date}")
    if vehicle.purchase_cents:
        lines.append(
            f"- Purchase price: {format_cents(vehicle.purchase_cents)}"
        )
    if vehicle.notes:
        lines.append(f"- Notes: {escape_md(vehicle.notes)}")
    lines.append("")

    lines += ["## Costs (all time)", ""]
    lines += [
        "| Item | Amount |",
        "| --- | ---: |",
        f"| Fuel | {format_cents(costs['fuel_cents'])} |",
        f"| Maintenance | {format_cents(costs['maintenance_cents'])} |",
        f"| Expenses | {format_cents(costs['expenses_cents'])} |",
        f"| Total | {format_cents(costs['total_cents'])} |",
        f"| Distance (recorded) | {costs['distance_km']} km |",
        "| Cost per km | "
        + (format_cents(costs["cents_per_km"])
           if costs["cents_per_km"] is not None else "-")
        + " |",
        "",
    ]
    if costs["expense_by_category"]:
        lines += ["### Expenses by category", ""]
        lines += ["| Category | Amount |", "| --- | ---: |"]
        for category in sorted(costs["expense_by_category"]):
            lines.append(
                f"| {escape_md(category)} | "
                f"{format_cents(costs['expense_by_category'][category])} |"
            )
        lines.append("")

    lines += ["## Fuel efficiency (full-tank method)", ""]
    if efficiency["ml_per_100km"] is None:
        lines.append(
            f"Not enough full-tank data yet ({efficiency['fills']} "
            "fill(s) recorded)."
        )
    else:
        lines.append(
            f"{format_litres(efficiency['ml_per_100km'])} litres per "
            f"100 km over {efficiency['distance_km']} km "
            f"({format_litres(efficiency['volume_ml'])} litres, "
            f"cost {format_cents(efficiency['cost_cents'])}, "
            f"{efficiency['fills']} fill(s) recorded)."
        )
    lines.append("")

    lines += ["## Maintenance plans", ""]
    if not plans:
        lines += ["No maintenance plans.", ""]
    else:
        lines += [
            "| Plan | Active | Status | Due date | Due km | "
            "Days left | Km left |",
            "| --- | --- | --- | --- | ---: | ---: | ---: |",
        ]
        for plan in plans:
            due = service.plan_due(plan, vehicle, day)
            lines.append(
                f"| {escape_md(plan.kind)} "
                f"| {'yes' if plan.active else 'no'} "
                f"| {due['status']} "
                f"| {_cell(due['due_date'])} "
                f"| {_cell(due['due_km'])} "
                f"| {_cell(due['days_left'])} "
                f"| {_cell(due['km_left'])} |"
            )
        lines.append("")

    lines += ["## Assignments", ""]
    if not assignments:
        lines += ["No assignments.", ""]
    else:
        lines += [
            "| Driver | Start | End | Odometer start | Odometer end |",
            "| --- | --- | --- | ---: | ---: |",
        ]
        for assignment in assignments:
            lines.append(
                f"| {escape_md(drivers.get(assignment.driver_id, '?'))} "
                f"| {assignment.start_date} "
                f"| {_cell(assignment.end_date)} "
                f"| {assignment.odometer_start_km} "
                f"| {_cell(assignment.odometer_end_km)} |"
            )
        lines.append("")

    lines += ["## Fuel log", ""]
    if not fuel:
        lines += ["No fuel logs.", ""]
    else:
        lines += [
            "| Date | Odometer km | Volume (litres) | Cost | "
            "Full tank | Driver | Notes |",
            "| --- | ---: | ---: | ---: | --- | --- | --- |",
        ]
        for log in fuel:
            driver_name = (
                drivers.get(log.driver_id, "?")
                if log.driver_id is not None else "-"
            )
            lines.append(
                f"| {log.date} "
                f"| {log.odometer_km} "
                f"| {format_litres(log.volume_ml)} "
                f"| {format_cents(log.cost_cents)} "
                f"| {'yes' if log.full_tank else 'no'} "
                f"| {escape_md(driver_name)} "
                f"| {escape_md(log.notes)} |"
            )
        lines.append("")

    lines += ["## Maintenance history", ""]
    if not maintenance:
        lines += ["No maintenance records.", ""]
    else:
        lines += [
            "| Date | Odometer km | Kind | Cost | Vendor | Notes |",
            "| --- | ---: | --- | ---: | --- | --- |",
        ]
        for record in maintenance:
            lines.append(
                f"| {record.date} "
                f"| {record.odometer_km} "
                f"| {escape_md(record.kind)} "
                f"| {format_cents(record.cost_cents)} "
                f"| {escape_md(record.vendor)} "
                f"| {escape_md(record.notes)} |"
            )
        lines.append("")

    lines += ["## Expenses", ""]
    if not expenses:
        lines += ["No expenses.", ""]
    else:
        lines += [
            "| Date | Category | Amount | Vendor | Notes |",
            "| --- | --- | ---: | --- | --- |",
        ]
        for expense in expenses:
            lines.append(
                f"| {expense.date} "
                f"| {escape_md(expense.category)} "
                f"| {format_cents(expense.amount_cents)} "
                f"| {escape_md(expense.vendor)} "
                f"| {escape_md(expense.notes)} |"
            )
        lines.append("")

    return _finish(lines)


def fleet_costs_report(service, start_date="", end_date="") -> str:
    """Per-vehicle cost table for a date range, with fleet totals."""
    start = _check_optional_date(start_date, "start_date")
    end = _check_optional_date(end_date, "end_date")
    if start and end and end < start:
        raise ValidationError(
            f"end_date {end} is before start_date {start}"
        )
    vehicles = service.store.list_vehicles()
    period = "all time"
    if start or end:
        period = f"{start or '...'} to {end or '...'}"
    lines = [f"# Fleet costs - {period}", ""]
    if not vehicles:
        lines.append("No vehicles.")
        return _finish(lines)
    lines += [
        "| Plate | Fuel | Maintenance | Expenses | Total | "
        "Distance km | Cost per km |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    totals = {"fuel_cents": 0, "maintenance_cents": 0,
              "expenses_cents": 0, "total_cents": 0, "distance_km": 0}
    by_category: dict = {}
    for vehicle in vehicles:
        costs = service.vehicle_costs(vehicle.id, start, end)
        for key in totals:
            totals[key] += costs[key]
        for category, amount in costs["expense_by_category"].items():
            by_category[category] = by_category.get(category, 0) + amount
        lines.append(
            f"| {escape_md(vehicle.plate)} "
            f"| {format_cents(costs['fuel_cents'])} "
            f"| {format_cents(costs['maintenance_cents'])} "
            f"| {format_cents(costs['expenses_cents'])} "
            f"| {format_cents(costs['total_cents'])} "
            f"| {costs['distance_km']} "
            f"| "
            + (format_cents(costs["cents_per_km"])
               if costs["cents_per_km"] is not None else "-")
            + " |"
        )
    lines.append(
        f"| **Fleet total** "
        f"| {format_cents(totals['fuel_cents'])} "
        f"| {format_cents(totals['maintenance_cents'])} "
        f"| {format_cents(totals['expenses_cents'])} "
        f"| {format_cents(totals['total_cents'])} "
        f"| {totals['distance_km']} | - |"
    )
    if by_category:
        lines += ["", "## Expenses by category", ""]
        lines += ["| Category | Amount |", "| --- | ---: |"]
        for category in sorted(by_category):
            lines.append(
                f"| {escape_md(category)} | "
                f"{format_cents(by_category[category])} |"
            )
    return _finish(lines)
