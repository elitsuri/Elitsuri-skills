"""Read-only reports for RepairDesk Pro.

All functions take the store first and return plain dicts/lists of
dicts. Money stays in integer cents (``*_cents`` keys); the Markdown
renderer formats cents as decimal strings.

Report rules (see ``docs/SPEC.md``):

- Overdue: non-terminal tickets whose ``due_on`` is before ``as_of``,
  most overdue first.
- Arrears: non-cancelled, non-``received`` tickets with a positive
  balance (total minus payments), largest balance first. ``received``
  tickets are excluded because no charge has been agreed yet; warranty
  tickets never appear because their balance is always 0.
- Workload: per non-archived technician, open-ticket count against
  capacity plus how many of those are overdue.
- Revenue: payments received in a ``YYYY-MM`` period, plus how many
  tickets were delivered in that period.
- Turnaround: average calendar days from ``received_on`` to
  ``delivered_on`` for tickets delivered in the period (or all
  delivered tickets when no period is given), always with the count
  denominator; the average is ``None`` when there is nothing to average.
"""

from __future__ import annotations

import re
from typing import Any

from . import domain, services
from .errors import ValidationError

__all__ = [
    "dashboard",
    "overdue",
    "arrears",
    "workload",
    "revenue",
    "turnaround",
    "low_stock_report",
    "render_markdown",
]

_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _as_of_date(as_of: Any) -> Any:
    return domain.parse_date(as_of, "as_of") if as_of else domain.today()


def _period(value: Any, field: str = "period") -> str:
    text = domain.clean_text(value, field, required=True, max_length=7)
    if not _PERIOD_RE.match(text):
        raise ValidationError(
            f"{field} must be a month like 2026-01", field=field
        )
    return text


def _customer_map(store: Any) -> dict[int, dict]:
    return {
        c["id"]: c for c in store.list_customers(include_archived=True)
    }


def _device_map(store: Any) -> dict[int, dict]:
    return {d["id"]: d for d in store.list_devices(include_archived=True)}


def _balances(store: Any, tickets: list[dict]) -> dict[int, tuple[int, int]]:
    """Map ticket id -> (total_cents, paid_cents) in two passes."""
    paid: dict[int, int] = {}
    for payment in store.list_payments():
        paid[payment["ticket_id"]] = (
            paid.get(payment["ticket_id"], 0) + payment["amount_cents"]
        )
    result: dict[int, tuple[int, int]] = {}
    for ticket in tickets:
        total = services.ticket_total_cents(store, ticket["id"])
        result[ticket["id"]] = (total, paid.get(ticket["id"], 0))
    return result


def dashboard(store: Any, as_of: Any = None) -> dict:
    """Headline counts for the shop as of a date (default today)."""
    as_of_date = _as_of_date(as_of)
    tickets = store.list_tickets()
    by_status = {status: 0 for status in domain.STATUSES}
    for ticket in tickets:
        by_status[ticket["status"]] = by_status.get(ticket["status"], 0) + 1
    open_by_status = {
        status: by_status[status] for status in domain.OPEN_STATUSES
    }
    arrears_rows = arrears(store)
    # Manual formatting: strftime("%Y") is not zero-padded for years
    # below 1000 on some platforms, which would break the period.
    period = f"{as_of_date.year:04d}-{as_of_date.month:02d}"
    return {
        "as_of": as_of_date.isoformat(),
        "customers": len(store.list_customers(include_archived=False)),
        "customers_total": len(store.list_customers(include_archived=True)),
        "technicians": len(store.list_technicians(include_archived=False)),
        "devices": len(store.list_devices(include_archived=False)),
        "parts": len(store.list_parts(include_archived=False)),
        "tickets_total": len(tickets),
        "open_tickets": sum(open_by_status.values()),
        "open_by_status": open_by_status,
        "tickets_by_status": by_status,
        "ready_count": by_status.get("ready", 0),
        "overdue_count": len(overdue(store, as_of_date.isoformat())),
        "low_stock_count": len(low_stock_report(store)),
        "arrears_count": len(arrears_rows),
        "arrears_total_cents": sum(
            row["balance_cents"] for row in arrears_rows
        ),
        "revenue_this_month_cents": revenue(store, period)["revenue_cents"],
        "revenue_period": period,
    }


def overdue(store: Any, as_of: Any = None) -> list[dict]:
    """Non-terminal tickets past their due date, most overdue first."""
    as_of_date = _as_of_date(as_of)
    customers = _customer_map(store)
    devices = _device_map(store)
    rows = []
    for ticket in store.list_tickets():
        if ticket["status"] in domain.TERMINAL_STATUSES:
            continue
        due = domain.parse_date(ticket["due_on"], "due_on")
        if due >= as_of_date:
            continue
        device = devices.get(ticket["device_id"], {})
        customer = customers.get(device.get("customer_id"), {})
        row = dict(ticket)
        row["ticket_id"] = ticket["id"]
        row["customer_id"] = device.get("customer_id")
        row["customer_name"] = customer.get("name", "")
        row["days_overdue"] = (as_of_date - due).days
        rows.append(row)
    rows.sort(key=lambda r: (r["due_on"], r["id"]))
    return rows


def arrears(store: Any) -> list[dict]:
    """Tickets owing money: non-cancelled, non-received, balance > 0.

    Largest balance first. Each row carries ``ticket_id``,
    ``customer_name``, ``balance_cents``, ``status``, and ``due_on``
    plus supporting fields.
    """
    tickets = [
        t
        for t in store.list_tickets()
        if t["status"] not in ("cancelled", "received")
    ]
    balances = _balances(store, tickets)
    customers = _customer_map(store)
    devices = _device_map(store)
    rows = []
    for ticket in tickets:
        total, paid = balances[ticket["id"]]
        balance = total - paid
        if balance <= 0:
            continue
        device = devices.get(ticket["device_id"], {})
        customer = customers.get(device.get("customer_id"), {})
        rows.append(
            {
                "ticket_id": ticket["id"],
                "customer_id": device.get("customer_id"),
                "customer_name": customer.get("name", ""),
                "device_id": ticket["device_id"],
                "technician_id": ticket["technician_id"],
                "status": ticket["status"],
                "priority": ticket["priority"],
                "received_on": ticket["received_on"],
                "due_on": ticket["due_on"],
                "total_cents": total,
                "paid_cents": paid,
                "balance_cents": balance,
            }
        )
    rows.sort(key=lambda r: (-r["balance_cents"], r["due_on"], r["ticket_id"]))
    return rows


def workload(store: Any, as_of: Any = None) -> list[dict]:
    """Open tickets per technician against capacity, busiest first."""
    as_of_date = _as_of_date(as_of)
    tickets = store.list_tickets()
    rows = []
    for technician in store.list_technicians(include_archived=False):
        mine = [
            t
            for t in tickets
            if t["technician_id"] == technician["id"]
            and t["status"] not in domain.TERMINAL_STATUSES
        ]
        overdue_count = sum(
            1
            for t in mine
            if domain.parse_date(t["due_on"], "due_on") < as_of_date
        )
        capacity = technician["max_open_tickets"]
        rows.append(
            {
                "technician_id": technician["id"],
                "technician_name": technician["name"],
                "name": technician["name"],
                "specialty": technician["specialty"],
                "open_count": len(mine),
                "open_tickets": len(mine),
                "capacity": capacity,
                "max_open_tickets": capacity,
                "overdue_count": overdue_count,
                "utilization": round(len(mine) / capacity, 4) if capacity else 0,
            }
        )
    rows.sort(key=lambda r: (-r["open_count"], r["technician_name"]))
    return rows


def revenue(store: Any, period: Any) -> dict:
    """Payments received and tickets delivered in a ``YYYY-MM`` month."""
    period = _period(period)
    payments = [
        p for p in store.list_payments() if p["paid_on"].startswith(period)
    ]
    delivered = [
        t
        for t in store.list_tickets(status="delivered")
        if (t["delivered_on"] or "").startswith(period)
    ]
    total = sum(p["amount_cents"] for p in payments)
    return {
        "period": period,
        "revenue_cents": total,
        "total_cents": total,
        "payments_count": len(payments),
        "delivered_count": len(delivered),
    }


def turnaround(store: Any, period: Any = None) -> dict:
    """Average received->delivered days, with the count denominator.

    With ``period`` (``YYYY-MM``) only tickets delivered in that month
    count; without it, all delivered tickets count. ``average_days`` is
    ``None`` when no ticket qualifies.
    """
    period = _period(period) if period else None
    spans = []
    for ticket in store.list_tickets(status="delivered"):
        if not ticket["delivered_on"]:
            continue
        if period and not ticket["delivered_on"].startswith(period):
            continue
        received = domain.parse_date(ticket["received_on"], "received_on")
        delivered = domain.parse_date(ticket["delivered_on"], "delivered_on")
        spans.append((delivered - received).days)
    total_days = sum(spans)
    return {
        "period": period,
        "count": len(spans),
        "total_days": total_days,
        "average_days": round(total_days / len(spans), 2) if spans else None,
        "min_days": min(spans) if spans else None,
        "max_days": max(spans) if spans else None,
    }


def low_stock_report(store: Any) -> list[dict]:
    """Parts at or below reorder level, with the shortage to cover."""
    rows = []
    for part in services.low_stock(store):
        row = dict(part)
        row["part_id"] = part["id"]
        row["shortage"] = max(0, part["reorder_level"] - part["stock_qty"])
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------

def _md_cell(value: Any) -> str:
    """Escape a value for a Markdown table cell."""
    text = "" if value is None else str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _md_money(cents: int) -> str:
    # format_money caps at the per-amount bound; report totals can exceed
    # it, so format without the domain bound check.
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(int(cents)), 100)
    return f"{sign}{whole}.{fraction:02d}"


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
    return "\n".join(lines)


def render_markdown(store: Any, kind: str, as_of: Any = None) -> str:
    """Render a report as Markdown.

    ``kind`` is one of ``dashboard``, ``arrears``, ``overdue``,
    ``workload``, ``low-stock`` (``low_stock`` also accepted).
    """
    kind = domain.clean_text(kind, "kind", required=True, max_length=30)
    kind = kind.lower().replace("_", "-")
    as_of_date = _as_of_date(as_of)
    as_of_iso = as_of_date.isoformat()

    if kind == "dashboard":
        data = dashboard(store, as_of_iso)
        lines = [
            f"# RepairDesk dashboard ({as_of_iso})",
            "",
            _table(
                ["Metric", "Value"],
                [
                    ["Customers", data["customers"]],
                    ["Technicians", data["technicians"]],
                    ["Open tickets", data["open_tickets"]],
                    ["Ready for pickup", data["ready_count"]],
                    ["Overdue tickets", data["overdue_count"]],
                    ["Low-stock parts", data["low_stock_count"]],
                    ["Arrears tickets", data["arrears_count"]],
                    ["Arrears total", _md_money(data["arrears_total_cents"])],
                    [
                        f"Revenue {data['revenue_period']}",
                        _md_money(data["revenue_this_month_cents"]),
                    ],
                ],
            ),
            "",
            "## Open tickets by status",
            "",
            _table(
                ["Status", "Tickets"],
                [
                    [status, count]
                    for status, count in data["open_by_status"].items()
                ],
            ),
        ]
        return "\n".join(lines) + "\n"

    if kind == "arrears":
        rows = arrears(store)
        lines = [f"# Arrears ({as_of_iso})", ""]
        if not rows:
            lines.append("No tickets in arrears.")
        else:
            lines.append(
                _table(
                    ["Ticket", "Customer", "Status", "Due", "Total",
                     "Paid", "Balance"],
                    [
                        [
                            r["ticket_id"],
                            r["customer_name"],
                            r["status"],
                            r["due_on"],
                            _md_money(r["total_cents"]),
                            _md_money(r["paid_cents"]),
                            _md_money(r["balance_cents"]),
                        ]
                        for r in rows
                    ],
                )
            )
            total = sum(r["balance_cents"] for r in rows)
            lines += ["", f"Total arrears: {_md_money(total)}"]
        return "\n".join(lines) + "\n"

    if kind == "overdue":
        rows = overdue(store, as_of_iso)
        lines = [f"# Overdue tickets ({as_of_iso})", ""]
        if not rows:
            lines.append("No overdue tickets.")
        else:
            lines.append(
                _table(
                    ["Ticket", "Customer", "Status", "Priority", "Due",
                     "Days overdue"],
                    [
                        [
                            r["ticket_id"],
                            r["customer_name"],
                            r["status"],
                            r["priority"],
                            r["due_on"],
                            r["days_overdue"],
                        ]
                        for r in rows
                    ],
                )
            )
        return "\n".join(lines) + "\n"

    if kind == "workload":
        rows = workload(store, as_of_iso)
        lines = [f"# Technician workload ({as_of_iso})", ""]
        if not rows:
            lines.append("No technicians.")
        else:
            lines.append(
                _table(
                    ["Technician", "Specialty", "Open", "Capacity",
                     "Overdue"],
                    [
                        [
                            r["technician_name"],
                            r["specialty"],
                            r["open_count"],
                            r["capacity"],
                            r["overdue_count"],
                        ]
                        for r in rows
                    ],
                )
            )
        return "\n".join(lines) + "\n"

    if kind == "low-stock":
        rows = low_stock_report(store)
        lines = [f"# Low-stock parts ({as_of_iso})", ""]
        if not rows:
            lines.append("No parts at or below reorder level.")
        else:
            lines.append(
                _table(
                    ["SKU", "Part", "Stock", "Reorder level", "Shortage"],
                    [
                        [
                            r["sku"],
                            r["name"],
                            r["stock_qty"],
                            r["reorder_level"],
                            r["shortage"],
                        ]
                        for r in rows
                    ],
                )
            )
        return "\n".join(lines) + "\n"

    raise ValidationError(
        "kind must be one of: dashboard, arrears, overdue, workload, "
        "low-stock",
        field="kind",
    )
