"""Owner reports for OptiDesk Pro (read-only queries).

Money is integer agorot, gross (VAT included) unless a field says
otherwise. Rates always carry their denominator so a percentage is
never quoted without its sample size. Sales are recognized on
delivery (``delivered_on``); cash collected is payments minus
refunds by payment date; the pipeline counts open orders by status.
"""

from __future__ import annotations

from datetime import date, timedelta

from .domain import parse_date, today_iso, validate_int
from .errors import NotFoundError, ValidationError
from .services import ORDER_STATUSES, OptiService


def _rows(store, sql, params=()):
    with store.lock:
        return [dict(row) for row in store.conn.execute(sql, params)]


def _scalar(store, sql, params=()):
    with store.lock:
        value = store.conn.execute(sql, params).fetchone()[0]
    return 0 if value is None else value


def _range(date_from, date_to):
    start = parse_date(date_from) if date_from else None
    end = parse_date(date_to) if date_to else None
    if start and end and end < start:
        raise ValidationError("date_to must not be before date_from.")
    return start, end


def dashboard(store, on_date=None) -> dict:
    """Headline numbers for one day (default today)."""
    day = parse_date(on_date) if on_date else date.today()
    day_iso = day.isoformat()
    next_iso = (day + timedelta(days=1)).isoformat()
    service = OptiService(store)
    arrears_data = arrears(store, today=day)
    return {
        "date": day_iso,
        "appointments_today": _scalar(
            store,
            "SELECT COUNT(*) FROM appointments"
            " WHERE start_at >= ? AND start_at < ?"
            " AND status != 'cancelled'", (day_iso, next_iso)),
        "active_customers": _scalar(
            store, "SELECT COUNT(*) FROM customers WHERE active = 1"),
        "orders_in_pipeline": _scalar(
            store,
            "SELECT COUNT(*) FROM orders WHERE status IN"
            " ('draft', 'sent_to_lab', 'in_production', 'ready')"),
        "orders_ready": _scalar(
            store, "SELECT COUNT(*) FROM orders WHERE status = 'ready'"),
        "low_stock_frames": len(service.low_stock_frames()),
        "prescriptions_expiring_30d": len(
            service.expiring_prescriptions(within_days=30, today=day)),
        "waiting_waitlist": _scalar(
            store, "SELECT COUNT(*) FROM waitlist WHERE status = 'waiting'"),
        "open_warranty_claims": _scalar(
            store,
            "SELECT COUNT(*) FROM warranty_claims"
            " WHERE status IN ('open', 'approved')"),
        "arrears_agorot": arrears_data["total_agorot"],
    }


def sales(store, date_from=None, date_to=None) -> dict:
    """Delivered-order sales and cash collected in a period.

    Sales (gross/net/VAT) count orders delivered in the period.
    Cash counts payments (deposits and payments minus refunds) whose
    payment date falls in the period, whatever order they belong to.
    A missing bound is open-ended.
    """
    start, end = _range(date_from, date_to)
    where, params = ["status = 'delivered'"], []
    if start:
        where.append("delivered_on >= ?")
        params.append(start.isoformat())
    if end:
        where.append("delivered_on <= ?")
        params.append(end.isoformat())
    row = _rows(
        store,
        "SELECT COUNT(*) AS orders_delivered,"
        " COALESCE(SUM(gross_agorot), 0) AS gross_agorot,"
        " COALESCE(SUM(net_agorot), 0) AS net_agorot,"
        " COALESCE(SUM(vat_agorot), 0) AS vat_agorot,"
        " COALESCE(SUM(discount_agorot), 0) AS discount_agorot"
        f" FROM orders WHERE {' AND '.join(where)}", params)[0]
    cash_where, cash_params = [], []
    if start:
        cash_where.append("date(created_at) >= ?")
        cash_params.append(start.isoformat())
    if end:
        cash_where.append("date(created_at) <= ?")
        cash_params.append(end.isoformat())
    cash_sql = ("SELECT COALESCE(SUM(amount_agorot), 0) FROM payments"
                + (f" WHERE {' AND '.join(cash_where)}" if cash_where
                   else ""))
    row["cash_collected_agorot"] = _scalar(store, cash_sql, cash_params)
    row["date_from"] = start.isoformat() if start else None
    row["date_to"] = end.isoformat() if end else None
    return row


def sales_by_month(store) -> list:
    """Monthly delivered sales merged with monthly cash collected.

    Months that have only cash (deposits for undelivered orders) or
    only deliveries are both included.
    """
    delivered = {
        row["month"]: row for row in _rows(
            store,
            "SELECT substr(delivered_on, 1, 7) AS month,"
            " COUNT(*) AS orders_delivered,"
            " SUM(gross_agorot) AS gross_agorot,"
            " SUM(net_agorot) AS net_agorot,"
            " SUM(vat_agorot) AS vat_agorot"
            " FROM orders WHERE status = 'delivered'"
            " GROUP BY month")}
    cash = {
        row["month"]: row["cash_collected_agorot"] for row in _rows(
            store,
            "SELECT substr(created_at, 1, 7) AS month,"
            " SUM(amount_agorot) AS cash_collected_agorot"
            " FROM payments GROUP BY month")}
    result = []
    for month in sorted(set(delivered) | set(cash)):
        row = delivered.get(month, {
            "orders_delivered": 0, "gross_agorot": 0,
            "net_agorot": 0, "vat_agorot": 0})
        result.append({
            "month": month,
            "orders_delivered": row["orders_delivered"],
            "gross_agorot": row["gross_agorot"],
            "net_agorot": row["net_agorot"],
            "vat_agorot": row["vat_agorot"],
            "cash_collected_agorot": cash.get(month, 0),
        })
    return result


def best_selling_frames(store, limit=10, date_from=None, date_to=None) -> list:
    """Frames ranked by non-cancelled orders (optionally by period)."""
    limit = validate_int(limit, "limit", minimum=1, maximum=1000)
    start, end = _range(date_from, date_to)
    where = ["o.frame_id IS NOT NULL", "o.status != 'cancelled'"]
    params = []
    if start:
        where.append("date(o.created_at) >= ?")
        params.append(start.isoformat())
    if end:
        where.append("date(o.created_at) <= ?")
        params.append(end.isoformat())
    return _rows(
        store,
        "SELECT f.id AS frame_id, f.brand, f.model, f.color, f.size,"
        " COUNT(*) AS orders,"
        " SUM(o.frame_price_agorot) AS frame_revenue_agorot,"
        " f.stock_qty"
        " FROM orders o JOIN frames f ON f.id = o.frame_id"
        f" WHERE {' AND '.join(where)}"
        " GROUP BY f.id ORDER BY orders DESC, frame_revenue_agorot DESC,"
        " f.id LIMIT ?", (*params, limit))


def order_pipeline(store) -> dict:
    """Open and closed orders by status, with money still to collect."""
    counts = {status: 0 for status in ORDER_STATUSES}
    gross = {status: 0 for status in ORDER_STATUSES}
    balance = {status: 0 for status in ORDER_STATUSES}
    for row in _rows(
            store,
            "SELECT status, COUNT(*) AS n, SUM(gross_agorot) AS gross,"
            " SUM(gross_agorot - paid_agorot) AS balance"
            " FROM orders GROUP BY status"):
        counts[row["status"]] = row["n"]
        gross[row["status"]] = row["gross"] or 0
        balance[row["status"]] = row["balance"] or 0
    open_statuses = ("draft", "sent_to_lab", "in_production", "ready")
    return {
        "counts_by_status": counts,
        "gross_by_status_agorot": gross,
        "balance_by_status_agorot": balance,
        "open_orders": sum(counts[s] for s in open_statuses),
        "open_balance_agorot": sum(balance[s] for s in open_statuses),
    }


def arrears(store, today=None) -> dict:
    """Unpaid balances already due, aged 0-30 / 31-60 / 61-90 / 90+.

    An order counts when it is not cancelled, still has a balance,
    and its due date (``due_on``, else the promised date, else the
    creation date) is on or before today.
    """
    today = parse_date(today) if today else date.today()
    rows = _rows(
        store,
        "SELECT o.id AS order_id, o.customer_id,"
        " c.name AS customer_name, o.status,"
        " o.gross_agorot, o.paid_agorot,"
        " o.gross_agorot - o.paid_agorot AS balance_agorot,"
        " COALESCE(o.due_on, o.promised_on, date(o.created_at))"
        "   AS due_on"
        " FROM orders o JOIN customers c ON c.id = o.customer_id"
        " WHERE o.status != 'cancelled'"
        " AND o.gross_agorot > o.paid_agorot"
        " AND COALESCE(o.due_on, o.promised_on, date(o.created_at)) <= ?"
        " ORDER BY due_on, o.id", (today.isoformat(),))
    buckets = {"0_30": 0, "31_60": 0, "61_90": 0, "over_90": 0}
    items = []
    for row in rows:
        age = (today - parse_date(row["due_on"])).days
        if age <= 30:
            bucket = "0_30"
        elif age <= 60:
            bucket = "31_60"
        elif age <= 90:
            bucket = "61_90"
        else:
            bucket = "over_90"
        buckets[bucket] += row["balance_agorot"]
        items.append({**row, "age_days": age, "bucket": bucket})
    return {
        "as_of": today.isoformat(),
        "total_agorot": sum(buckets.values()),
        "buckets_agorot": buckets,
        "items": items,
    }


def recall_list(store, within_days=30, today=None) -> list:
    """Customers whose latest prescription expires within the window."""
    return OptiService(store).expiring_prescriptions(
        within_days=within_days, today=today)


def low_stock(store) -> list:
    """Active frames at or below reorder level, with restock value."""
    rows = OptiService(store).low_stock_frames()
    for row in rows:
        row["shortfall"] = max(0, row["reorder_level"] + 1 - row["stock_qty"])
        row["restock_cost_agorot"] = row["shortfall"] * row["cost_agorot"]
    return rows


def inventory_value(store) -> dict:
    """Stock on hand at cost and at retail price (active frames)."""
    row = _rows(
        store,
        "SELECT COUNT(*) AS frame_models,"
        " COALESCE(SUM(stock_qty), 0) AS units,"
        " COALESCE(SUM(stock_qty * cost_agorot), 0) AS cost_agorot,"
        " COALESCE(SUM(stock_qty * price_agorot), 0) AS retail_agorot"
        " FROM frames WHERE active = 1")[0]
    return row


def lab_overdue(store, today=None) -> list:
    """Lab orders past their expected date and not yet received."""
    today = parse_date(today) if today else date.today()
    rows = _rows(
        store,
        "SELECT l.*, s.name AS supplier_name, o.customer_id"
        " FROM lab_orders l"
        " JOIN suppliers s ON s.id = l.supplier_id"
        " JOIN orders o ON o.id = l.order_id"
        " WHERE l.status IN ('pending', 'sent', 'in_production')"
        " AND l.expected_on IS NOT NULL AND l.expected_on < ?"
        " ORDER BY l.expected_on, l.id", (today.isoformat(),))
    for row in rows:
        row["days_overdue"] = (today - parse_date(row["expected_on"])).days
    return rows


def appointment_outcomes(store, date_from=None, date_to=None) -> dict:
    """Completed / no-show / cancelled counts with explicit rates."""
    start, end = _range(date_from, date_to)
    where, params = [], []
    if start:
        where.append("date(start_at) >= ?")
        params.append(start.isoformat())
    if end:
        where.append("date(start_at) <= ?")
        params.append(end.isoformat())
    counts = {row["status"]: row["n"] for row in _rows(
        store,
        "SELECT status, COUNT(*) AS n FROM appointments"
        + (f" WHERE {' AND '.join(where)}" if where else "")
        + " GROUP BY status", params)}
    completed = counts.get("completed", 0)
    no_show = counts.get("no_show", 0)
    denominator = completed + no_show
    return {
        "booked": counts.get("booked", 0),
        "completed": completed,
        "no_show": no_show,
        "cancelled": counts.get("cancelled", 0),
        "denominator": denominator,
        "no_show_rate_pct": round(100.0 * no_show / denominator, 1)
        if denominator else None,
    }


def warranty_summary(store, today=None) -> dict:
    """Warranties in force and claim counts by status."""
    today_iso_value = (parse_date(today) if today
                       else date.today()).isoformat()
    claims = {row["status"]: row["n"] for row in _rows(
        store,
        "SELECT status, COUNT(*) AS n FROM warranty_claims"
        " GROUP BY status")}
    return {
        "as_of": today_iso_value,
        "warranties_total": _scalar(
            store, "SELECT COUNT(*) FROM warranties"),
        "frame_warranties_active": _scalar(
            store,
            "SELECT COUNT(*) FROM warranties"
            " WHERE starts_on <= ? AND frame_expires_on >= ?",
            (today_iso_value, today_iso_value)),
        "lens_warranties_active": _scalar(
            store,
            "SELECT COUNT(*) FROM warranties"
            " WHERE starts_on <= ? AND lens_expires_on >= ?",
            (today_iso_value, today_iso_value)),
        "claims_by_status": {
            status: claims.get(status, 0)
            for status in ("open", "approved", "rejected", "resolved")},
    }


def customer_statement(store, customer_id) -> dict:
    """One customer's orders, payments and outstanding balance."""
    service = OptiService(store)
    customer = service.get_customer(customer_id)  # raises NotFoundError
    orders = service.list_orders(customer_id=customer["id"])
    payments = _rows(
        store,
        "SELECT p.* FROM payments p JOIN orders o ON o.id = p.order_id"
        " WHERE o.customer_id = ? ORDER BY p.id", (customer["id"],))
    open_orders = [o for o in orders if o["status"] != "cancelled"]
    return {
        "customer": customer,
        "orders": orders,
        "payments": payments,
        "total_gross_agorot": sum(o["gross_agorot"] for o in open_orders),
        "total_paid_agorot": sum(o["paid_agorot"] for o in open_orders),
        "balance_agorot": sum(o["balance_agorot"] for o in open_orders),
        "latest_prescription": service.latest_prescription(customer["id"]),
    }


def schedule(store, date_from, date_to) -> list:
    """Appointments starting in [date_from, date_to)."""
    start, end = _range(date_from, date_to)
    if start is None or end is None:
        raise ValidationError("schedule requires date_from and date_to.")
    return OptiService(store).list_appointments(
        date_from=start.isoformat(), date_to=end.isoformat())
