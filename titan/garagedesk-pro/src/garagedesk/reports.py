"""Read-only reports for GarageDesk Pro.

Every function accepts a :class:`~garagedesk.store.Store`, performs no
writes, and returns plain dicts/lists.  Money is always integer cents in
``*_cents`` fields; a matching ``*_display`` string (major units, via
:func:`garagedesk.domain.format_money`) is added next to each cents field.

Conventions (also relied on by the tests):

* "Open" work orders are those not in a terminal status
  (``delivered`` / ``cancelled``).
* Void charges and voided payments never count toward revenue,
  collected, outstanding, or arrears figures.
* ``revenue_report`` selects billed charges by billing period: the
  charge ``period`` (``YYYY-MM`` of billing) must fall in a month
  overlapping the range; legacy rows with an empty ``period`` fall back
  to ``due_date`` inside the range.  Collected payments are selected
  by ``payment_date``.  The result carries a ``basis`` field stating
  this.  ``outstanding_cents`` there is the remaining
  balance of the charges selected for the range, whenever their
  payments were made; ``collected_cents`` is cash received inside the
  range, and ``collected_for_billed_cents`` is payments (any date)
  against the selected charges.
* Low stock means an active part with
  ``stock_qty <= COALESCE(reorder_level, settings low_stock_threshold)``.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from .domain import (
    CHARGE_KINDS,
    WARRANTY_STATUSES,
    WORK_ORDER_STATUSES,
    format_money,
    parse_date,
)
from .errors import NotFoundError, ValidationError

__all__ = [
    "dashboard",
    "work_order_pipeline",
    "mechanic_workload",
    "bay_utilization",
    "revenue_report",
    "arrears_report",
    "parts_report",
    "customer_statement",
    "vehicle_history",
    "service_due_report",
    "warranty_report",
]

_TERMINAL_WORK_ORDERS = ("delivered", "cancelled")
_INACTIVE_APPOINTMENTS = ("cancelled", "no_show")
# Line total in cents, round-half-up; qty_milli and prices are >= 0.
_LINE_TOTAL_SQL = "((qty_milli * unit_price_cents + 500) / 1000)"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _today() -> str:
    return date.today().isoformat()


def _check_date(value, field: str) -> str:
    """Validate an ISO date through the domain layer; return ISO text."""
    if value is None:
        return _today()
    return parse_date(value, field)


def _add_days(iso_date: str, days: int) -> str:
    return (date.fromisoformat(iso_date) + timedelta(days=days)).isoformat()


def _days_between(start_iso: str, end_iso: str) -> int:
    """Whole days from ``start_iso`` to ``end_iso`` (end - start)."""
    return (date.fromisoformat(end_iso) - date.fromisoformat(start_iso)).days


def _with_display(row: dict) -> dict:
    """Add a ``*_display`` string beside every ``*_cents`` int in a row."""
    for key in list(row):
        if key.endswith("_cents") and isinstance(row[key], int):
            row.setdefault(key[: -len("_cents")] + "_display",
                           format_money(row[key]))
    return row


def _scalar(store, sql: str, params=()) -> int:
    row = store.one(sql, params)
    if not row:
        return 0
    value = next(iter(row.values()))
    return int(value) if value is not None else 0


def _low_stock_threshold(store) -> int:
    row = store.one(
        "SELECT value FROM settings WHERE key = 'low_stock_threshold'")
    try:
        return int(row["value"]) if row else 5
    except (TypeError, ValueError):
        return 5


def _paid_by_charge(store) -> dict:
    """Map charge_id -> non-voided paid cents."""
    rows = store.all(
        "SELECT charge_id, COALESCE(SUM(amount_cents), 0) AS paid_cents "
        "FROM payments WHERE voided = 0 GROUP BY charge_id")
    return {r["charge_id"]: int(r["paid_cents"]) for r in rows}


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------

def dashboard(store, on_date=None) -> dict:
    """Headline counts and money for ``on_date`` (default: today)."""
    on_date = _check_date(on_date, "on_date")
    threshold = _low_stock_threshold(store)

    customers = _scalar(store, "SELECT COUNT(*) FROM customers")
    active_customers = _scalar(
        store, "SELECT COUNT(*) FROM customers WHERE active = 1")
    vehicles = _scalar(store, "SELECT COUNT(*) FROM vehicles")
    active_vehicles = _scalar(
        store, "SELECT COUNT(*) FROM vehicles WHERE active = 1")

    by_status = {status: 0 for status in WORK_ORDER_STATUSES}
    for row in store.all(
            "SELECT status, COUNT(*) AS n FROM work_orders GROUP BY status"):
        if row["status"] in by_status:
            by_status[row["status"]] = int(row["n"])
    open_by_status = {s: n for s, n in by_status.items()
                      if s not in _TERMINAL_WORK_ORDERS}
    open_work_orders = sum(open_by_status.values())

    appointments_today = _scalar(
        store,
        "SELECT COUNT(*) FROM appointments "
        "WHERE substr(starts_at, 1, 10) = ? "
        "AND status NOT IN ('cancelled', 'no_show')", (on_date,))
    appointments_today_total = _scalar(
        store,
        "SELECT COUNT(*) FROM appointments "
        "WHERE substr(starts_at, 1, 10) = ?", (on_date,))

    billed = _scalar(
        store,
        "SELECT COALESCE(SUM(total_cents), 0) FROM charges "
        "WHERE status != 'void'")
    collected = _scalar(
        store,
        "SELECT COALESCE(SUM(p.amount_cents), 0) FROM payments p "
        "JOIN charges c ON c.id = p.charge_id "
        "WHERE p.voided = 0 AND c.status != 'void'")
    outstanding = billed - collected

    paid = _paid_by_charge(store)
    overdue_count = 0
    overdue_cents = 0
    for charge in store.all(
            "SELECT id, total_cents FROM charges "
            "WHERE status IN ('unpaid', 'partial') AND due_date < ?",
            (on_date,)):
        balance = int(charge["total_cents"]) - paid.get(charge["id"], 0)
        if balance > 0:
            overdue_count += 1
            overdue_cents += balance

    low_stock_count = _scalar(
        store,
        "SELECT COUNT(*) FROM parts WHERE active = 1 "
        "AND stock_qty <= COALESCE(reorder_level, ?)", (threshold,))
    warranties_active = _scalar(
        store,
        "SELECT COUNT(*) FROM warranties WHERE status = 'active'")
    service_due_count = len(service_due_report(store, on_date=on_date))

    result = {
        "on_date": on_date,
        "customers": customers,
        "customer_count": customers,
        "active_customers": active_customers,
        "vehicles": vehicles,
        "vehicle_count": vehicles,
        "active_vehicles": active_vehicles,
        "mechanics": _scalar(store, "SELECT COUNT(*) FROM mechanics"),
        "bays": _scalar(store, "SELECT COUNT(*) FROM bays"),
        "parts": _scalar(store, "SELECT COUNT(*) FROM parts"),
        "work_orders_by_status": by_status,
        "open_work_orders_by_status": open_by_status,
        "open_work_orders": open_work_orders,
        "open_work_orders_count": open_work_orders,
        "appointments_today": appointments_today,
        "appointments_today_count": appointments_today,
        "appointments_today_total": appointments_today_total,
        "revenue_billed_cents": billed,
        "billed_cents": billed,
        "revenue_collected_cents": collected,
        "collected_cents": collected,
        "outstanding_cents": outstanding,
        "overdue_count": overdue_count,
        "overdue_cents": overdue_cents,
        "low_stock_count": low_stock_count,
        "warranties_active": warranties_active,
        "active_warranties_count": warranties_active,
        "service_due_count": service_due_count,
        "counts": {
            "customers": customers,
            "vehicles": vehicles,
            "open_work_orders": open_work_orders,
            "appointments_today": appointments_today,
            "overdue": overdue_count,
            "low_stock": low_stock_count,
            "warranties_active": warranties_active,
            "service_due": service_due_count,
        },
    }
    return _with_display(result)


# --------------------------------------------------------------------------
# Work orders / mechanics / bays
# --------------------------------------------------------------------------

def work_order_pipeline(store) -> list:
    """Per-status work-order count and line value, in status order.

    Every status in ``WORK_ORDER_STATUSES`` appears, even when empty.
    ``value_cents`` is the sum of the work orders' line totals.
    """
    counts = {status: 0 for status in WORK_ORDER_STATUSES}
    values = {status: 0 for status in WORK_ORDER_STATUSES}
    for row in store.all(
            "SELECT status, COUNT(*) AS n FROM work_orders GROUP BY status"):
        if row["status"] in counts:
            counts[row["status"]] = int(row["n"])
    for row in store.all(
            "SELECT w.status AS status, "
            f"COALESCE(SUM({_LINE_TOTAL_SQL.replace('qty_milli', 'l.qty_milli').replace('unit_price_cents', 'l.unit_price_cents')}), 0) AS value_cents "
            "FROM work_order_lines l "
            "JOIN work_orders w ON w.id = l.work_order_id GROUP BY w.status"):
        if row["status"] in values:
            values[row["status"]] = int(row["value_cents"])
    return [
        _with_display({
            "status": status,
            "count": counts[status],
            "value_cents": values[status],
        })
        for status in WORK_ORDER_STATUSES
    ]


def mechanic_workload(store, on_date=None) -> list:
    """Open work orders and booked labor hours per mechanic.

    Labor is attributed to the line's mechanic, falling back to the
    work order's mechanic.  Only labor lines on open (non-terminal)
    work orders count.  Every mechanic appears, even with no work; an
    ``Unassigned`` row (``mechanic_id`` None) is appended when open
    work or labor has no mechanic.  When ``on_date`` is given, each row
    also carries ``appointments_on_date`` for that day.
    """
    if on_date is not None:
        on_date = _check_date(on_date, "on_date")

    rows = {}
    order = []
    for mech in store.all(
            "SELECT id, full_name, role, active FROM mechanics "
            "ORDER BY full_name, id"):
        entry = {
            "mechanic_id": mech["id"],
            "full_name": mech["full_name"],
            "name": mech["full_name"],
            "role": mech["role"],
            "active": mech["active"],
            "open_work_orders": 0,
            "labor_qty_milli": 0,
            "labor_value_cents": 0,
            "appointments_on_date": 0 if on_date else None,
        }
        rows[mech["id"]] = entry
        order.append(entry)

    def bucket(mechanic_id):
        if mechanic_id not in rows:
            entry = {
                "mechanic_id": mechanic_id,
                "full_name": "Unassigned" if mechanic_id is None else "",
                "name": "Unassigned" if mechanic_id is None else "",
                "role": None,
                "active": None,
                "open_work_orders": 0,
                "labor_qty_milli": 0,
                "labor_value_cents": 0,
                "appointments_on_date": 0 if on_date else None,
            }
            rows[mechanic_id] = entry
            order.append(entry)
        return rows[mechanic_id]

    for row in store.all(
            "SELECT mechanic_id, COUNT(*) AS n FROM work_orders "
            "WHERE status NOT IN ('delivered', 'cancelled') "
            "GROUP BY mechanic_id"):
        bucket(row["mechanic_id"])["open_work_orders"] = int(row["n"])

    for row in store.all(
            "SELECT COALESCE(l.mechanic_id, w.mechanic_id) AS mechanic_id, "
            "COALESCE(SUM(l.qty_milli), 0) AS qty_milli, "
            f"COALESCE(SUM({_LINE_TOTAL_SQL.replace('qty_milli', 'l.qty_milli').replace('unit_price_cents', 'l.unit_price_cents')}), 0) AS value_cents "
            "FROM work_order_lines l "
            "JOIN work_orders w ON w.id = l.work_order_id "
            "WHERE l.kind = 'labor' "
            "AND w.status NOT IN ('delivered', 'cancelled') "
            "GROUP BY COALESCE(l.mechanic_id, w.mechanic_id)"):
        entry = bucket(row["mechanic_id"])
        entry["labor_qty_milli"] = int(row["qty_milli"])
        entry["labor_value_cents"] = int(row["value_cents"])

    if on_date:
        for row in store.all(
                "SELECT mechanic_id, COUNT(*) AS n FROM appointments "
                "WHERE substr(starts_at, 1, 10) = ? "
                "AND status NOT IN ('cancelled', 'no_show') "
                "AND mechanic_id IS NOT NULL GROUP BY mechanic_id",
                (on_date,)):
            bucket(row["mechanic_id"])["appointments_on_date"] = int(row["n"])

    # Drop a synthetic bucket that ended up with nothing to report.
    result = []
    for entry in order:
        if entry["mechanic_id"] is None and not (
                entry["open_work_orders"] or entry["labor_qty_milli"]):
            continue
        entry["labor_hours_milli"] = entry["labor_qty_milli"]
        entry["labor_hours"] = entry["labor_qty_milli"] / 1000
        result.append(_with_display(entry))
    return result


def _parse_moment(value: str) -> datetime:
    text = value.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValidationError(f"invalid datetime value: {value!r}")


def bay_utilization(store, start_date, end_date) -> dict:
    """Booked minutes and utilization per bay over a date range.

    Capacity is 10 hours (600 minutes) per bay per day, inclusive of
    both range endpoints.  Cancelled / no-show appointments are
    excluded; appointments overlapping the range are clamped to it, so
    a multi-day booking only counts its minutes inside the range.
    ``utilization_bps`` is booked/capacity in basis points, rounded
    half-up (10000 bps = 100%).
    """
    start = parse_date(start_date, "start_date")
    end = parse_date(end_date, "end_date")
    if end < start:
        raise ValidationError("end_date must not be before start_date")
    days = _days_between(start, end) + 1
    capacity_per_bay = 600 * days
    range_start = datetime.combine(date.fromisoformat(start), time.min)
    range_end = range_start + timedelta(days=days)

    bays = {}
    order = []
    for bay in store.all(
            "SELECT id, name, kind, active FROM bays ORDER BY name, id"):
        entry = {
            "bay_id": bay["id"],
            "bay_name": bay["name"],
            "name": bay["name"],
            "kind": bay["kind"],
            "active": bay["active"],
            "booked_minutes": 0,
            "appointment_count": 0,
            "capacity_minutes": capacity_per_bay,
        }
        bays[bay["id"]] = entry
        order.append(entry)

    for appt in store.all(
            "SELECT bay_id, starts_at, ends_at FROM appointments "
            "WHERE bay_id IS NOT NULL "
            "AND status NOT IN ('cancelled', 'no_show') "
            "AND ends_at > ? AND starts_at < ?",
            (range_start.strftime("%Y-%m-%d %H:%M"),
             range_end.strftime("%Y-%m-%d %H:%M"))):
        entry = bays.get(appt["bay_id"])
        if entry is None:
            continue
        begins = max(_parse_moment(appt["starts_at"]), range_start)
        finishes = min(_parse_moment(appt["ends_at"]), range_end)
        minutes = int((finishes - begins).total_seconds() // 60)
        if minutes > 0:
            entry["booked_minutes"] += minutes
            entry["appointment_count"] += 1

    for entry in order:
        booked = entry["booked_minutes"]
        entry["utilization_bps"] = (
            (booked * 10000 + capacity_per_bay // 2) // capacity_per_bay
            if capacity_per_bay else 0)
        entry["utilization_percent"] = entry["utilization_bps"] / 100

    return {
        "start_date": start,
        "end_date": end,
        "days": days,
        "capacity_minutes_per_bay": capacity_per_bay,
        "bays": order,
    }


# --------------------------------------------------------------------------
# Money reports
# --------------------------------------------------------------------------

def revenue_report(store, start_date, end_date) -> dict:
    """Billed / collected / outstanding money over a date range.

    Billed charges (non-void) are selected by billing period: their
    ``period`` (``YYYY-MM`` of the billing month) must overlap the
    inclusive range; legacy rows with an empty ``period`` fall back to
    ``due_date`` inside the range.  Collected payments (non-voided, on
    non-void charges) are selected by ``payment_date`` inside the
    range.  ``outstanding_cents`` is the unpaid balance of the
    selected charges regardless of when payments were made.  The
    ``basis`` key in the result states the selection basis.
    """
    start = parse_date(start_date, "start_date")
    end = parse_date(end_date, "end_date")
    if end < start:
        raise ValidationError("end_date must not be before start_date")

    # Billing-period basis: period is YYYY-MM, so a charge billed in a
    # month overlapping [start, end] counts.  Legacy rows with an
    # empty period fall back to their due_date.
    charges = store.all(
        "SELECT id, kind, subtotal_cents, discount_cents, tax_cents, "
        "total_cents FROM charges "
        "WHERE status != 'void' AND ("
        "  (period != '' AND period BETWEEN ? AND ?) "
        "  OR (period = '' AND due_date BETWEEN ? AND ?)) "
        "ORDER BY due_date, id", (start[:7], end[:7], start, end))
    paid = _paid_by_charge(store)

    by_kind = {
        kind: {"kind": kind, "charge_count": 0, "subtotal_cents": 0,
               "discount_cents": 0, "tax_cents": 0, "total_cents": 0,
               "collected_cents": 0, "outstanding_cents": 0}
        for kind in CHARGE_KINDS
    }
    totals = {"subtotal_cents": 0, "discount_cents": 0, "tax_cents": 0,
              "total_cents": 0}
    collected_for_billed = 0
    for charge in charges:
        bucket = by_kind.setdefault(
            charge["kind"],
            {"kind": charge["kind"], "charge_count": 0, "subtotal_cents": 0,
             "discount_cents": 0, "tax_cents": 0, "total_cents": 0,
             "collected_cents": 0, "outstanding_cents": 0})
        bucket["charge_count"] += 1
        charge_paid = paid.get(charge["id"], 0)
        collected_for_billed += charge_paid
        bucket["collected_cents"] += charge_paid
        bucket["outstanding_cents"] += int(charge["total_cents"]) - charge_paid
        for field in totals:
            totals[field] += int(charge[field])
            bucket[field] += int(charge[field])
    for bucket in by_kind.values():
        _with_display(bucket)

    collected_row = store.one(
        "SELECT COALESCE(SUM(p.amount_cents), 0) AS collected_cents, "
        "COUNT(*) AS payment_count FROM payments p "
        "JOIN charges c ON c.id = p.charge_id "
        "WHERE p.voided = 0 AND c.status != 'void' "
        "AND p.payment_date BETWEEN ? AND ?", (start, end))
    collected = int(collected_row["collected_cents"])

    result = {
        "start_date": start,
        "end_date": end,
        "basis": ("billed by billing period (charges.period, YYYY-MM; "
                  "legacy empty period falls back to due_date); "
                  "collected by payment_date"),
        "charge_count": len(charges),
        "payment_count": int(collected_row["payment_count"]),
        "subtotal_cents": totals["subtotal_cents"],
        "discount_cents": totals["discount_cents"],
        "tax_cents": totals["tax_cents"],
        "billed_cents": totals["total_cents"],
        "total_cents": totals["total_cents"],
        "collected_cents": collected,
        "collected_for_billed_cents": collected_for_billed,
        "outstanding_cents": totals["total_cents"] - collected_for_billed,
        "by_kind": by_kind,
        "by_charge_kind": by_kind,
    }
    return _with_display(result)


def arrears_report(store, on_date=None) -> dict:
    """Unpaid/partial charges past their due date, grouped by customer."""
    on_date = _check_date(on_date, "on_date")
    paid = _paid_by_charge(store)

    charges = []
    grouped = {}
    for charge in store.all(
            "SELECT c.id, c.customer_id, cu.full_name AS customer_name, "
            "c.work_order_id, c.kind, c.description, c.total_cents, "
            "c.due_date, c.status FROM charges c "
            "JOIN customers cu ON cu.id = c.customer_id "
            "WHERE c.status IN ('unpaid', 'partial') AND c.due_date < ? "
            "ORDER BY c.due_date, c.id", (on_date,)):
        charge_paid = paid.get(charge["id"], 0)
        balance = int(charge["total_cents"]) - charge_paid
        if balance <= 0:
            continue
        row = _with_display({
            "charge_id": charge["id"],
            "id": charge["id"],
            "customer_id": charge["customer_id"],
            "customer_name": charge["customer_name"],
            "work_order_id": charge["work_order_id"],
            "kind": charge["kind"],
            "description": charge["description"],
            "status": charge["status"],
            "due_date": charge["due_date"],
            "days_overdue": _days_between(charge["due_date"], on_date),
            "total_cents": int(charge["total_cents"]),
            "paid_cents": charge_paid,
            "balance_cents": balance,
            "outstanding_cents": balance,
        })
        charges.append(row)
        group = grouped.setdefault(charge["customer_id"], {
            "customer_id": charge["customer_id"],
            "customer_name": charge["customer_name"],
            "charge_count": 0,
            "total_cents": 0,
            "paid_cents": 0,
            "balance_cents": 0,
            "outstanding_cents": 0,
            "oldest_due_date": charge["due_date"],
            "max_days_overdue": 0,
        })
        group["charge_count"] += 1
        group["total_cents"] += row["total_cents"]
        group["paid_cents"] += charge_paid
        group["balance_cents"] += balance
        group["outstanding_cents"] += balance
        group["oldest_due_date"] = min(group["oldest_due_date"],
                                       charge["due_date"])
        group["max_days_overdue"] = max(group["max_days_overdue"],
                                        row["days_overdue"])

    by_customer = sorted(
        (_with_display(g) for g in grouped.values()),
        key=lambda g: (-g["balance_cents"], g["customer_name"]))
    total_balance = sum(c["balance_cents"] for c in charges)
    result = {
        "on_date": on_date,
        "charges": charges,
        "count": len(charges),
        "charge_count": len(charges),
        "customer_count": len(by_customer),
        "total_cents": sum(c["total_cents"] for c in charges),
        "paid_cents": sum(c["paid_cents"] for c in charges),
        "balance_cents": total_balance,
        "outstanding_cents": total_balance,
        "overdue_cents": total_balance,
        "by_customer": by_customer,
        "customers": by_customer,
    }
    return _with_display(result)


def parts_report(store) -> dict:
    """Stock valuation, low-stock parts, and movement summary.

    Valuation covers every part row (active or not) at current stock;
    the low-stock list contains active parts only.
    """
    threshold = _low_stock_threshold(store)
    parts = []
    low_stock = []
    value_cost = 0
    value_price = 0
    total_units = 0
    for part in store.all(
            "SELECT id, sku, name, category, unit_cost_cents, "
            "unit_price_cents, stock_qty, reorder_level, supplier, active "
            "FROM parts ORDER BY sku, id"):
        stock = int(part["stock_qty"])
        reorder = part["reorder_level"]
        effective_reorder = threshold if reorder is None else int(reorder)
        row = _with_display({
            "part_id": part["id"],
            "id": part["id"],
            "sku": part["sku"],
            "name": part["name"],
            "category": part["category"],
            "supplier": part["supplier"],
            "active": part["active"],
            "stock_qty": stock,
            "reorder_level": reorder,
            "effective_reorder_level": effective_reorder,
            "unit_cost_cents": int(part["unit_cost_cents"]),
            "unit_price_cents": int(part["unit_price_cents"]),
            "stock_value_cost_cents": stock * int(part["unit_cost_cents"]),
            "stock_value_price_cents": stock * int(part["unit_price_cents"]),
            "low_stock": bool(part["active"]) and stock <= effective_reorder,
        })
        parts.append(row)
        value_cost += row["stock_value_cost_cents"]
        value_price += row["stock_value_price_cents"]
        total_units += stock
        if row["low_stock"]:
            low_stock.append(row)

    by_reason = []
    movement_count = 0
    units_in = 0
    units_out = 0
    for row in store.all(
            "SELECT reason, COUNT(*) AS n, "
            "COALESCE(SUM(delta_qty), 0) AS net_qty, "
            "COALESCE(SUM(CASE WHEN delta_qty > 0 THEN delta_qty ELSE 0 END), 0) AS in_qty, "
            "COALESCE(SUM(CASE WHEN delta_qty < 0 THEN -delta_qty ELSE 0 END), 0) AS out_qty "
            "FROM stock_movements GROUP BY reason ORDER BY reason"):
        by_reason.append({
            "reason": row["reason"],
            "count": int(row["n"]),
            "net_qty": int(row["net_qty"]),
            "units_in": int(row["in_qty"]),
            "units_out": int(row["out_qty"]),
        })
        movement_count += int(row["n"])
        units_in += int(row["in_qty"])
        units_out += int(row["out_qty"])

    movements = {
        "count": movement_count,
        "movement_count": movement_count,
        "units_in": units_in,
        "units_out": units_out,
        "net_qty": units_in - units_out,
        "total_delta_qty": units_in - units_out,
        "by_reason": by_reason,
    }
    result = {
        "parts": parts,
        "part_count": len(parts),
        "total_units": total_units,
        "stock_value_cost_cents": value_cost,
        "total_stock_value_at_cost_cents": value_cost,
        "stock_value_price_cents": value_price,
        "total_stock_value_at_price_cents": value_price,
        "low_stock": low_stock,
        "low_stock_count": len(low_stock),
        "movements_summary": movements,
        "stock_movements_summary": movements,
    }
    return _with_display(result)


# --------------------------------------------------------------------------
# Per-customer / per-vehicle
# --------------------------------------------------------------------------

def customer_statement(store, customer_id) -> dict:
    """All charges and payments for one customer, with balance.

    Void charges are listed (flagged by status) but excluded from the
    billed/balance totals; voided payments are listed but excluded
    from the paid total.
    """
    customer = store.one(
        "SELECT id, full_name, kind, email, phone, address, tax_id, "
        "notes, active FROM customers WHERE id = ?", (customer_id,))
    if customer is None:
        raise NotFoundError(f"customer {customer_id!r} not found")
    paid = _paid_by_charge(store)

    charges = []
    billed = 0
    for charge in store.all(
            "SELECT id, work_order_id, kind, description, subtotal_cents, "
            "discount_cents, tax_cents, total_cents, tax_rate_bps, "
            "due_date, status, period FROM charges "
            "WHERE customer_id = ? ORDER BY due_date, id", (customer_id,)):
        charge_paid = paid.get(charge["id"], 0)
        row = dict(charge)
        row["charge_id"] = charge["id"]
        row["paid_cents"] = charge_paid
        row["balance_cents"] = (
            0 if charge["status"] == "void"
            else int(charge["total_cents"]) - charge_paid)
        charges.append(_with_display(row))
        if charge["status"] != "void":
            billed += int(charge["total_cents"])

    payments = []
    paid_total = 0
    for payment in store.all(
            "SELECT p.id, p.charge_id, p.payment_date, p.amount_cents, "
            "p.method, p.reference, p.voided, c.description AS charge_description "
            "FROM payments p JOIN charges c ON c.id = p.charge_id "
            "WHERE c.customer_id = ? ORDER BY p.payment_date, p.id",
            (customer_id,)):
        row = dict(payment)
        row["payment_id"] = payment["id"]
        payments.append(_with_display(row))
        if not payment["voided"]:
            paid_total += int(payment["amount_cents"])

    # Payments on void charges cannot exist through the services layer;
    # if imported data has them, keep the balance reconciled with the
    # non-void billed total.
    paid_on_live = sum(
        c["paid_cents"] for c in charges if c["status"] != "void")
    result = {
        "customer": dict(customer),
        "customer_id": customer["id"],
        "customer_name": customer["full_name"],
        "charges": charges,
        "payments": payments,
        "charge_count": len(charges),
        "payment_count": len(payments),
        "total_billed_cents": billed,
        "billed_cents": billed,
        "total_paid_cents": paid_total,
        "paid_cents": paid_total,
        "balance_cents": billed - paid_on_live,
        "outstanding_cents": billed - paid_on_live,
    }
    return _with_display(result)


def vehicle_history(store, vehicle_id) -> dict:
    """Work orders, service records, and warranties for one vehicle."""
    vehicle = store.one(
        "SELECT v.id, v.customer_id, v.plate, v.make, v.model, v.year, "
        "v.vin, v.fuel, v.odometer_km, v.notes, v.active, "
        "cu.full_name AS customer_name FROM vehicles v "
        "JOIN customers cu ON cu.id = v.customer_id WHERE v.id = ?",
        (vehicle_id,))
    if vehicle is None:
        raise NotFoundError(f"vehicle {vehicle_id!r} not found")

    work_orders = []
    total_value = 0
    for wo in store.all(
            "SELECT id, appointment_id, mechanic_id, bay_id, status, "
            "complaint, diagnosis, odometer_in_km, odometer_out_km, "
            "opened_on, promised_on, completed_on, delivered_on, notes "
            "FROM work_orders WHERE vehicle_id = ? "
            "ORDER BY opened_on, id", (vehicle_id,)):
        totals = store.one(
            "SELECT COUNT(*) AS line_count, "
            f"COALESCE(SUM({_LINE_TOTAL_SQL}), 0) AS value_cents, "
            f"COALESCE(SUM(CASE WHEN kind = 'labor' THEN {_LINE_TOTAL_SQL} ELSE 0 END), 0) AS labor_cents, "
            f"COALESCE(SUM(CASE WHEN kind = 'part' THEN {_LINE_TOTAL_SQL} ELSE 0 END), 0) AS parts_cents "
            "FROM work_order_lines WHERE work_order_id = ?", (wo["id"],))
        row = dict(wo)
        row["work_order_id"] = wo["id"]
        row["vehicle_id"] = vehicle_id
        row["line_count"] = int(totals["line_count"])
        row["value_cents"] = int(totals["value_cents"])
        row["subtotal_cents"] = row["value_cents"]
        row["labor_cents"] = int(totals["labor_cents"])
        row["parts_cents"] = int(totals["parts_cents"])
        work_orders.append(_with_display(row))
        if wo["status"] != "cancelled":
            total_value += row["value_cents"]

    service_records = [dict(r) for r in store.all(
        "SELECT id, vehicle_id, work_order_id, service_kind, performed_on, "
        "odometer_km, next_due_on, next_due_km, notes FROM service_records "
        "WHERE vehicle_id = ? ORDER BY performed_on, id", (vehicle_id,))]
    warranties = [dict(r) for r in store.all(
        "SELECT id, work_order_id, vehicle_id, description, starts_on, "
        "expires_on, odometer_limit_km, status, claim_notes "
        "FROM warranties WHERE vehicle_id = ? ORDER BY starts_on, id",
        (vehicle_id,))]

    result = {
        "vehicle": dict(vehicle),
        "vehicle_id": vehicle["id"],
        "plate": vehicle["plate"],
        "customer_id": vehicle["customer_id"],
        "customer_name": vehicle["customer_name"],
        "work_orders": work_orders,
        "service_records": service_records,
        "warranties": warranties,
        "work_order_count": len(work_orders),
        "service_record_count": len(service_records),
        "warranty_count": len(warranties),
        "total_work_order_value_cents": total_value,
    }
    return _with_display(result)


# --------------------------------------------------------------------------
# Service due / warranties
# --------------------------------------------------------------------------

def service_due_report(store, on_date=None, within_days=None):
    """Vehicles due for service; wraps ``services.service_due``.

    Returns whatever list ``services.service_due`` returns.  A local
    fallback implementing the same rule is used only if the services
    module is unavailable (for example while it is still being built).
    """
    on_date = _check_date(on_date, "on_date")
    try:
        from . import services
        return services.service_due(store, on_date, within_days=within_days)
    except (ImportError, AttributeError):
        return _service_due_fallback(store, on_date, within_days)


def _service_due_fallback(store, on_date, within_days):
    if within_days is None:
        row = store.one(
            "SELECT value FROM settings WHERE key = 'service_reminder_days'")
        try:
            within_days = int(row["value"]) if row else 30
        except (TypeError, ValueError):
            within_days = 30
    horizon = _add_days(on_date, int(within_days))
    latest = {}
    for record in store.all(
            "SELECT sr.id, sr.vehicle_id, sr.work_order_id, sr.service_kind, "
            "sr.performed_on, sr.odometer_km, sr.next_due_on, sr.next_due_km, "
            "sr.notes, v.plate, v.customer_id, v.odometer_km AS vehicle_odometer_km "
            "FROM service_records sr JOIN vehicles v ON v.id = sr.vehicle_id "
            "ORDER BY sr.performed_on, sr.id"):
        latest[(record["vehicle_id"], record["service_kind"])] = record
    due = []
    for record in latest.values():
        days_until = (_days_between(on_date, record["next_due_on"])
                      if record["next_due_on"] else None)
        km_until = (int(record["next_due_km"])
                    - int(record["vehicle_odometer_km"])
                    if record["next_due_km"] is not None else None)
        date_due = bool(record["next_due_on"]
                        and record["next_due_on"] <= horizon)
        km_due = km_until is not None and km_until <= 500
        if not (date_due or km_due):
            continue
        row = dict(record)
        row["days_until"] = days_until
        row["km_until"] = km_until
        row["overdue"] = bool(
            (days_until is not None and days_until < 0)
            or (km_until is not None and km_until < 0))
        row["date_overdue"] = bool(days_until is not None and days_until < 0)
        row["km_overdue"] = bool(km_until is not None and km_until < 0)
        due.append(row)
    due.sort(key=lambda r: (r["next_due_on"] or "9999-12-31",
                            r["vehicle_id"], r["service_kind"]))
    return due


def warranty_report(store, on_date=None) -> dict:
    """Warranty counts by status and those expiring within 30 days."""
    on_date = _check_date(on_date, "on_date")
    horizon = _add_days(on_date, 30)

    counts = {status: 0 for status in WARRANTY_STATUSES}
    for row in store.all(
            "SELECT status, COUNT(*) AS n FROM warranties GROUP BY status"):
        if row["status"] in counts:
            counts[row["status"]] = int(row["n"])

    def warranty_rows(where, params):
        return [dict(r) for r in store.all(
            "SELECT w.id, w.work_order_id, w.vehicle_id, v.plate, "
            "w.description, w.starts_on, w.expires_on, "
            "w.odometer_limit_km, w.status, w.claim_notes "
            "FROM warranties w JOIN vehicles v ON v.id = w.vehicle_id "
            f"WHERE {where} ORDER BY w.expires_on, w.id", params)]

    expiring = warranty_rows(
        "w.status = 'active' AND w.expires_on BETWEEN ? AND ?",
        (on_date, horizon))
    for row in expiring:
        row["days_until_expiry"] = _days_between(on_date, row["expires_on"])
    expired_active = warranty_rows(
        "w.status = 'active' AND w.expires_on < ?", (on_date,))
    for row in expired_active:
        row["days_until_expiry"] = _days_between(on_date, row["expires_on"])

    return {
        "on_date": on_date,
        "counts_by_status": counts,
        "by_status": counts,
        "total": sum(counts.values()),
        "total_count": sum(counts.values()),
        "active_count": counts.get("active", 0),
        "expiring_within_30_days": expiring,
        "expiring_count": len(expiring),
        "expiring_within_30_days_count": len(expiring),
        "expired_but_active": expired_active,
        "expired_but_active_count": len(expired_active),
    }
