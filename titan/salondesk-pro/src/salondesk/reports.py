"""Reporting queries for SalonDesk Pro.

All functions take a ``store`` object exposing ``.conn`` (an sqlite3
connection with a Row factory) and ``.lock`` (a re-entrant lock).
They return plain dicts / lists of dicts.  Money is always integer cents.

Cash model: ``gift_card`` payments are redemptions, not new cash (the
cash was received when the card was sold and recorded then), so every
cash/revenue figure here -- dashboard revenue, monthly payments,
profit summary -- excludes ``method='gift_card'`` payments. A client
statement is a ledger, not a cash report, so it still shows redemption
payments and they count toward settling that client's charges.
Dates are ISO ``YYYY-MM-DD`` strings (``datetime.date`` objects are also
accepted on input).  Datetime columns are compared by their date part,
so both ``YYYY-MM-DD HH:MM`` and ``YYYY-MM-DDTHH:MM:SS`` values work.
"""

from __future__ import annotations

import datetime as _dt
import re
from decimal import Decimal, ROUND_HALF_UP

try:  # Normal package import.
    from .errors import NotFoundError, ValidationError
except Exception:  # pragma: no cover - standalone loading fallback
    try:
        from salondesk.errors import NotFoundError, ValidationError  # type: ignore
    except Exception:  # pragma: no cover

        class ValidationError(Exception):
            """Raised when caller-supplied input is invalid."""

        class NotFoundError(Exception):
            """Raised when a requested record does not exist."""


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_date(value, field, *, required=True):
    """Return a ``datetime.date`` or raise ValidationError."""
    if value is None:
        if required:
            raise ValidationError(f"{field} is required")
        return None
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if _DATE_RE.match(text):
            try:
                return _dt.date.fromisoformat(text)
            except ValueError:
                pass
    raise ValidationError(f"{field} must be a date in YYYY-MM-DD format")


def _parse_range(date_from, date_to):
    start = _parse_date(date_from, "date_from", required=False)
    end = _parse_date(date_to, "date_to", required=False)
    if start is not None and end is not None and start > end:
        raise ValidationError("date_from must not be after date_to")
    return start, end


def _rows(store, sql, params=()):
    with store.lock:
        cursor = store.conn.execute(sql, params)
        return [dict(row) for row in cursor.fetchall()]


def _one(store, sql, params=()):
    rows = _rows(store, sql, params)
    return rows[0] if rows else None


def _scalar(store, sql, params=()):
    row = _one(store, sql, params)
    if not row:
        return 0
    value = next(iter(row.values()))
    return 0 if value is None else value


def dashboard(store, on_date=None):
    """Headline numbers for one day (today by default)."""
    day = _parse_date(on_date, "on_date", required=False) or _dt.date.today()
    iso = day.isoformat()

    def appt_count(status=None):
        if status is None:
            return _scalar(
                store,
                "SELECT COUNT(*) FROM appointments WHERE substr(start_at,1,10)=?",
                (iso,),
            )
        return _scalar(
            store,
            "SELECT COUNT(*) FROM appointments "
            "WHERE substr(start_at,1,10)=? AND status=?",
            (iso, status),
        )

    return {
        "date": iso,
        "appointments_today": appt_count(),
        "completed_today": appt_count("completed"),
        "cancelled_today": appt_count("cancelled"),
        "no_shows_today": appt_count("no_show"),
        "revenue_today_cents": _scalar(
            store,
            "SELECT COALESCE(SUM(amount_cents),0) FROM payments "
            "WHERE substr(created_at,1,10)=? AND method != 'gift_card'",
            (iso,),
        ),
        "outstanding_cents": _scalar(
            store,
            "SELECT COALESCE(SUM(total_cents-paid_cents),0) FROM charges "
            "WHERE status IN ('open','partial')",
        ),
        "clients": _scalar(store, "SELECT COUNT(*) FROM clients"),
        "active_stylists": _scalar(
            store, "SELECT COUNT(*) FROM stylists WHERE active=1"
        ),
        "low_stock_count": _scalar(
            store,
            "SELECT COUNT(*) FROM products "
            "WHERE active=1 AND stock<=reorder_level",
        ),
        "waitlist_waiting": _scalar(
            store, "SELECT COUNT(*) FROM waitlist WHERE status='waiting'"
        ),
        "gift_card_liability_cents": _scalar(
            store,
            "SELECT COALESCE(SUM(balance_cents),0) FROM gift_cards "
            "WHERE active=1",
        ),
    }


def schedule(store, date_from, date_to):
    """Appointments in a date range, joined with display names."""
    start, end = _parse_range(date_from, date_to)
    if start is None or end is None:
        raise ValidationError("date_from and date_to are required")
    return _rows(
        store,
        """
        SELECT a.*, c.name AS client_name, s.name AS stylist_name,
               sv.name AS service_name, st.name AS station_name
        FROM appointments a
        LEFT JOIN clients c ON c.id = a.client_id
        LEFT JOIN stylists s ON s.id = a.stylist_id
        LEFT JOIN services sv ON sv.id = a.service_id
        LEFT JOIN stations st ON st.id = a.station_id
        WHERE substr(a.start_at,1,10) BETWEEN ? AND ?
        ORDER BY a.start_at, a.id
        """,
        (start.isoformat(), end.isoformat()),
    )


def arrears(store, today=None):
    """Open/partial charges with a balance, aged by due date."""
    ref = _parse_date(today, "today", required=False) or _dt.date.today()
    rows = _rows(
        store,
        """
        SELECT ch.*, c.name AS client_name,
               (ch.total_cents - ch.paid_cents) AS balance_cents
        FROM charges ch
        LEFT JOIN clients c ON c.id = ch.client_id
        WHERE ch.status IN ('open','partial')
          AND (ch.total_cents - ch.paid_cents) > 0
        ORDER BY (ch.due_on IS NULL), ch.due_on, ch.id
        """,
    )
    for row in rows:
        days = 0
        due_raw = row.get("due_on")
        if due_raw:
            try:
                due = _dt.date.fromisoformat(str(due_raw)[:10])
            except ValueError:
                due = None
            if due is not None:
                days = max(0, (ref - due).days)
        row["days_overdue"] = days
        if days == 0:
            bucket = "current"
        elif days <= 30:
            bucket = "1-30"
        elif days <= 60:
            bucket = "31-60"
        elif days <= 90:
            bucket = "61-90"
        else:
            bucket = "90+"
        row["bucket"] = bucket
    return rows


def stylist_commissions(store, date_from=None, date_to=None):
    """Completed-appointment revenue and commission per stylist.

    Commission is revenue * commission_bp / 10000, rounded half-up to
    whole cents (standard money rounding).
    """
    start, end = _parse_range(date_from, date_to)
    # Exclude appointments whose only charge was voided: the work was
    # written off, so it earns no commission. Package completions have
    # no charge at all and still count.
    clauses = [
        "a.status='completed'",
        "NOT (EXISTS (SELECT 1 FROM charges vc "
        "WHERE vc.appointment_id = a.id AND vc.status = 'void') "
        "AND NOT EXISTS (SELECT 1 FROM charges lc "
        "WHERE lc.appointment_id = a.id AND lc.status != 'void'))",
    ]
    params = []
    if start is not None:
        clauses.append("substr(a.start_at,1,10) >= ?")
        params.append(start.isoformat())
    if end is not None:
        clauses.append("substr(a.start_at,1,10) <= ?")
        params.append(end.isoformat())
    rows = _rows(
        store,
        f"""
        SELECT s.id AS stylist_id, s.name AS stylist_name,
               s.commission_bp AS commission_bp,
               COUNT(a.id) AS completed_appointments,
               COALESCE(SUM(a.price_cents),0) AS service_revenue_cents
        FROM stylists s
        LEFT JOIN appointments a
               ON a.stylist_id = s.id AND {' AND '.join(clauses)}
        GROUP BY s.id, s.name, s.commission_bp
        ORDER BY s.name, s.id
        """,
        params,
    )
    for row in rows:
        revenue = row["service_revenue_cents"] or 0
        bp = row.pop("commission_bp") or 0
        row["service_revenue_cents"] = revenue
        row["commission_cents"] = int(
            (Decimal(revenue) * Decimal(bp) / Decimal(10000)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
    return rows


def revenue_by_month(store):
    """Monthly charges (non-void), cash payments, expenses and net cash.

    ``payments_cents`` is cash-like money only: gift-card redemptions
    are excluded because that cash was counted at card sale.
    """
    charges = {
        r["month"]: r["total"]
        for r in _rows(
            store,
            "SELECT substr(created_at,1,7) AS month, "
            "COALESCE(SUM(total_cents),0) AS total FROM charges "
            "WHERE status != 'void' AND created_at IS NOT NULL "
            "GROUP BY month",
        )
        if r["month"]
    }
    payments = {
        r["month"]: r["total"]
        for r in _rows(
            store,
            "SELECT substr(created_at,1,7) AS month, "
            "COALESCE(SUM(amount_cents),0) AS total FROM payments "
            "WHERE created_at IS NOT NULL AND method != 'gift_card' "
            "GROUP BY month",
        )
        if r["month"]
    }
    expenses = {
        r["month"]: r["total"]
        for r in _rows(
            store,
            "SELECT substr(spent_on,1,7) AS month, "
            "COALESCE(SUM(amount_cents),0) AS total FROM expenses "
            "WHERE spent_on IS NOT NULL GROUP BY month",
        )
        if r["month"]
    }
    months = sorted(set(charges) | set(payments) | set(expenses))
    return [
        {
            "month": month,
            "charges_cents": charges.get(month, 0),
            "payments_cents": payments.get(month, 0),
            "expenses_cents": expenses.get(month, 0),
            "net_cents": payments.get(month, 0) - expenses.get(month, 0),
        }
        for month in months
    ]


def client_statement(store, client_id):
    """Full statement for one client; NotFoundError if missing."""
    if isinstance(client_id, bool) or not isinstance(client_id, int):
        raise ValidationError("client_id must be an integer")
    client = _one(store, "SELECT * FROM clients WHERE id=?", (client_id,))
    if client is None:
        raise NotFoundError(f"client {client_id} not found")
    charges = _rows(
        store,
        "SELECT *, CASE WHEN status='void' THEN 0 "
        "ELSE (total_cents-paid_cents) END AS balance_cents FROM charges "
        "WHERE client_id=? ORDER BY created_at, id",
        (client_id,),
    )
    payments = _rows(
        store,
        """
        SELECT p.*, ch.status AS charge_status FROM payments p
        JOIN charges ch ON ch.id = p.charge_id
        WHERE ch.client_id=?
        ORDER BY p.created_at, p.id
        """,
        (client_id,),
    )
    appointments = _rows(
        store,
        """
        SELECT a.*, s.name AS stylist_name, sv.name AS service_name,
               st.name AS station_name
        FROM appointments a
        LEFT JOIN stylists s ON s.id = a.stylist_id
        LEFT JOIN services sv ON sv.id = a.service_id
        LEFT JOIN stations st ON st.id = a.station_id
        WHERE a.client_id=?
        ORDER BY a.start_at, a.id
        """,
        (client_id,),
    )
    total_charged = sum(
        c["total_cents"] or 0 for c in charges if c.get("status") != "void"
    )
    total_paid = sum(
        p["amount_cents"] or 0
        for p in payments
        if p.get("charge_status") != "void"
    )
    return {
        "client": client,
        "charges": charges,
        "payments": payments,
        "total_charged_cents": total_charged,
        "total_paid_cents": total_paid,
        "balance_cents": total_charged - total_paid,
        "appointments": appointments,
    }


def low_stock(store):
    """Active products at or below their reorder level."""
    return _rows(
        store,
        "SELECT * FROM products WHERE active=1 AND stock<=reorder_level "
        "ORDER BY stock, name, id",
    )


def package_balances(store, client_id=None):
    """Packages with remaining sessions and an expired flag."""
    params = []
    where = ""
    if client_id is not None:
        if isinstance(client_id, bool) or not isinstance(client_id, int):
            raise ValidationError("client_id must be an integer")
        where = "WHERE p.client_id=?"
        params.append(client_id)
    rows = _rows(
        store,
        f"""
        SELECT p.*, c.name AS client_name,
               (p.total_sessions - p.used_sessions) AS remaining_sessions
        FROM packages p
        LEFT JOIN clients c ON c.id = p.client_id
        {where}
        ORDER BY p.expires_on IS NULL, p.expires_on, p.id
        """,
        params,
    )
    today = _dt.date.today()
    for row in rows:
        expired = False
        raw = row.get("expires_on")
        if raw:
            try:
                expired = _dt.date.fromisoformat(str(raw)[:10]) < today
            except ValueError:
                expired = False
        row["expired"] = expired
    return rows


def no_show_report(store):
    """Per-client no-show / cancelled / completed counts and rate.

    ``no_show_rate`` is no-shows divided by all resolved appointments
    (completed + cancelled + no_show), 0.0 when there are none.
    """
    rows = _rows(
        store,
        """
        SELECT c.id AS client_id, c.name AS client_name,
               SUM(CASE WHEN a.status='no_show' THEN 1 ELSE 0 END)
                   AS no_show_count,
               SUM(CASE WHEN a.status='cancelled' THEN 1 ELSE 0 END)
                   AS cancelled_count,
               SUM(CASE WHEN a.status='completed' THEN 1 ELSE 0 END)
                   AS completed_count
        FROM clients c
        LEFT JOIN appointments a ON a.client_id = c.id
        GROUP BY c.id, c.name
        """,
    )
    for row in rows:
        for key in ("no_show_count", "cancelled_count", "completed_count"):
            row[key] = row[key] or 0
        resolved = (
            row["no_show_count"] + row["cancelled_count"] + row["completed_count"]
        )
        row["no_show_rate"] = (
            round(row["no_show_count"] / resolved, 4) if resolved else 0.0
        )
    rows.sort(
        key=lambda r: (-r["no_show_rate"], -r["no_show_count"], r["client_name"] or "")
    )
    return rows


def utilization(store, date_from, date_to):
    """Booked minutes and completed count per stylist in a range."""
    start, end = _parse_range(date_from, date_to)
    if start is None or end is None:
        raise ValidationError("date_from and date_to are required")
    return _rows(
        store,
        """
        SELECT s.id AS stylist_id, s.name AS stylist_name,
               COALESCE(SUM(CASE
                   WHEN a.status IN ('scheduled','confirmed','completed')
                   THEN a.duration_min ELSE 0 END),0) AS booked_minutes,
               SUM(CASE WHEN a.status='completed' THEN 1 ELSE 0 END)
                   AS completed_count,
               SUM(CASE
                   WHEN a.status IN ('scheduled','confirmed','completed')
                   THEN 1 ELSE 0 END) AS booked_appointments
        FROM stylists s
        LEFT JOIN appointments a
               ON a.stylist_id = s.id
              AND substr(a.start_at,1,10) BETWEEN ? AND ?
        GROUP BY s.id, s.name
        ORDER BY s.name, s.id
        """,
        (start.isoformat(), end.isoformat()),
    )


def profit_summary(store, date_from=None, date_to=None):
    """Cash payments, expenses, net cash and VAT collected in a range.

    ``payments_cents`` excludes gift-card redemptions (counted as cash
    when the card was sold).
    """
    start, end = _parse_range(date_from, date_to)

    def bounds(column):
        clauses, params = [], []
        if start is not None:
            clauses.append(f"substr({column},1,10) >= ?")
            params.append(start.isoformat())
        if end is not None:
            clauses.append(f"substr({column},1,10) <= ?")
            params.append(end.isoformat())
        return clauses, params

    p_clauses, p_params = bounds("created_at")
    p_clauses.append("method != 'gift_card'")
    payments = _scalar(
        store,
        "SELECT COALESCE(SUM(amount_cents),0) FROM payments WHERE "
        + " AND ".join(p_clauses),
        p_params,
    )
    e_clauses, e_params = bounds("spent_on")
    expenses = _scalar(
        store,
        "SELECT COALESCE(SUM(amount_cents),0) FROM expenses"
        + ((" WHERE " + " AND ".join(e_clauses)) if e_clauses else ""),
        e_params,
    )
    v_clauses, v_params = bounds("created_at")
    vat = _scalar(
        store,
        "SELECT COALESCE(SUM(vat_cents),0) FROM charges WHERE status != 'void'"
        + ((" AND " + " AND ".join(v_clauses)) if v_clauses else ""),
        v_params,
    )
    return {
        "date_from": start.isoformat() if start else None,
        "date_to": end.isoformat() if end else None,
        "payments_cents": payments,
        "expenses_cents": expenses,
        "net_cents": payments - expenses,
        "vat_collected_cents": vat,
    }
