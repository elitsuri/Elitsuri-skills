"""Owner reports for CateringDesk Pro.

Revenue is recognized on completed events (and, for pipeline views,
on confirmed ones) from the accepted quote, net of VAT, re-priced
for the final guest count at ``max(final, guaranteed)`` guests -
down as well as up, matching the amount due. Every rate report
carries its denominator so small samples are never dressed up as
percentages without context.
"""

from __future__ import annotations

from datetime import date, timedelta

from .domain import (
    effective_quote_totals,
    parse_date,
    parse_datetime,
    round_half_up_div,
    today_iso,
    vat_split,
)
from .errors import ValidationError


def _accepted_quotes(service):
    with service.store.lock:
        rows = service.store.conn.execute(
            "SELECT q.*, e.event_type, e.status AS event_status, "
            "e.start_at, e.expected_guests, e.guaranteed_guests, "
            "e.final_guests, e.client_id "
            "FROM quotes q JOIN events e ON e.id = q.event_id "
            "WHERE q.status = 'accepted'").fetchall()
    return [dict(r) for r in rows]


def _effective_totals(quote_row) -> dict:
    """Accepted-quote totals re-priced for the final guest count at
    max(final, guaranteed), down as well as up (includes the
    effective ``billable_guests``)."""
    return effective_quote_totals(
        quote_row, expected=quote_row["expected_guests"],
        guaranteed=quote_row["guaranteed_guests"],
        final=quote_row["final_guests"])


def dashboard(service, on_date=None) -> dict:
    day = parse_date(on_date) if on_date else date.today()
    horizon = day + timedelta(days=30)
    with service.store.lock:
        conn = service.store.conn
        counts = {
            row["status"]: row["n"] for row in conn.execute(
                "SELECT status, COUNT(*) AS n FROM events GROUP BY status")}
        upcoming = conn.execute(
            "SELECT COUNT(*) AS n FROM events "
            "WHERE status IN ('confirmed', 'in_production') "
            "AND date(start_at) BETWEEN ? AND ?",
            (day.isoformat(), horizon.isoformat())).fetchone()["n"]
        open_quotes = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(gross_cents), 0) AS gross "
            "FROM quotes WHERE status IN ('draft', 'sent')").fetchone()
        cash = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM payments"
        ).fetchone()["total"]
    balances = unpaid_balances(service, on_date=day)
    return {
        "as_of": day.isoformat(),
        "events_by_status": counts,
        "upcoming_confirmed_30d": upcoming,
        "open_quotes": open_quotes["n"],
        "open_quotes_gross_cents": open_quotes["gross"],
        "cash_collected_cents": cash,
        "unpaid_balance_cents": sum(b["balance_cents"] for b in balances),
        "events_with_balance": len(balances),
    }


def revenue_by_month(service, include_confirmed=False) -> list[dict]:
    """Net/VAT/gross revenue per event month (completed events by
    default; optionally confirmed pipeline too)."""
    wanted = ("completed", "confirmed", "in_production") \
        if include_confirmed else ("completed",)
    months: dict[str, dict] = {}
    for quote in _accepted_quotes(service):
        if quote["event_status"] not in wanted:
            continue
        month = quote["start_at"][:7]
        totals = _effective_totals(quote)
        entry = months.setdefault(month, {
            "month": month, "events": 0, "net_cents": 0,
            "vat_cents": 0, "gross_cents": 0})
        entry["events"] += 1
        entry["net_cents"] += totals["net_cents"]
        entry["vat_cents"] += totals["vat_cents"]
        entry["gross_cents"] += totals["gross_cents"]
    return [months[key] for key in sorted(months)]


def revenue_by_event_type(service, include_confirmed=False) -> list[dict]:
    wanted = ("completed", "confirmed", "in_production") \
        if include_confirmed else ("completed",)
    by_type: dict[str, dict] = {}
    for quote in _accepted_quotes(service):
        if quote["event_status"] not in wanted:
            continue
        totals = _effective_totals(quote)
        entry = by_type.setdefault(quote["event_type"], {
            "event_type": quote["event_type"], "events": 0,
            "net_cents": 0, "vat_cents": 0, "gross_cents": 0,
            "guests_billed": 0})
        entry["events"] += 1
        entry["net_cents"] += totals["net_cents"]
        entry["vat_cents"] += totals["vat_cents"]
        entry["gross_cents"] += totals["gross_cents"]
        entry["guests_billed"] += totals["billable_guests"]
    result = sorted(by_type.values(), key=lambda e: -e["net_cents"])
    for entry in result:
        entry["avg_net_per_event_cents"] = round_half_up_div(
            entry["net_cents"], entry["events"])
    return result


def upcoming_events(service, days=30, on_date=None) -> list[dict]:
    if days < 0:
        raise ValidationError("days must not be negative.")
    day = parse_date(on_date) if on_date else date.today()
    horizon = day + timedelta(days=days)
    events = service.list_events(
        date_from=day.isoformat(), date_to=horizon.isoformat() + "T23:59:59")
    result = []
    for event in events:
        if event["status"] in ("completed", "cancelled"):
            continue
        balance = service.event_balance(event["id"])
        prep = service.list_prep_tasks(event["id"])
        result.append({
            **event,
            "balance_cents": balance["balance_cents"],
            "amount_due_cents": balance["amount_due_cents"],
            "paid_cents": balance["paid_cents"],
            "prep_pending": sum(1 for t in prep if t["status"] == "pending"),
            "prep_done": sum(1 for t in prep if t["status"] == "done"),
        })
    return result


def unpaid_balances(service, on_date=None) -> list[dict]:
    """Events that still owe money, with the balance aged from the
    event date (money for a future event is not yet arrears)."""
    day = parse_date(on_date) if on_date else date.today()
    result = []
    for event in service.list_events():
        if event["status"] in ("inquiry", "quoted"):
            continue
        balance = service.event_balance(event["id"])
        if balance["balance_cents"] <= 0:
            continue
        event_day = parse_date(event["start_at"][:10])
        age = (day - event_day).days
        if age >= 0:
            age_label = f"{age} days since event"
        elif event["status"] == "cancelled":
            age_label = (f"cancelled; event date was {-age} days in "
                         "the future, fee already due")
        else:
            age_label = f"event in {-age} days (not yet due)"
        result.append({
            "event_id": event["id"], "title": event["title"],
            "client_name": event["client_name"],
            "event_type": event["event_type"], "status": event["status"],
            "start_at": event["start_at"],
            "amount_due_cents": balance["amount_due_cents"],
            "paid_cents": balance["paid_cents"],
            "balance_cents": balance["balance_cents"],
            "days_since_event": age,
            "age_label": age_label,
        })
    result.sort(key=lambda e: (-e["days_since_event"], e["event_id"]))
    return result


def arrears_aging(service, on_date=None) -> dict:
    """Balances already due (event date reached, or a cancellation
    fee, which is due immediately even when the cancelled event date
    is still in the future) bucketed 0-30 / 31-60 / 61-90 / 91+
    days."""
    day = parse_date(on_date) if on_date else date.today()
    buckets = {"0-30": 0, "31-60": 0, "61-90": 0, "91+": 0}
    counts = {"0-30": 0, "31-60": 0, "61-90": 0, "91+": 0}
    not_yet_due = 0
    for balance in unpaid_balances(service, on_date=day):
        age = balance["days_since_event"]
        if age < 0 and balance["status"] != "cancelled":
            not_yet_due += balance["balance_cents"]
            continue
        age = max(age, 0)
        if age <= 30:
            key = "0-30"
        elif age <= 60:
            key = "31-60"
        elif age <= 90:
            key = "61-90"
        else:
            key = "91+"
        buckets[key] += balance["balance_cents"]
        counts[key] += 1
    return {
        "as_of": day.isoformat(),
        "buckets_cents": buckets,
        "bucket_event_counts": counts,
        "total_arrears_cents": sum(buckets.values()),
        "not_yet_due_cents": not_yet_due,
    }


def staff_hours(service, date_from=None, date_to=None) -> list[dict]:
    """Hours and labor cost per staff member (non-cancelled shifts)."""
    sql = ("SELECT a.*, s.name AS staff_name FROM staff_assignments a "
           "JOIN staff s ON s.id = a.staff_id WHERE a.status != 'cancelled'")
    params = []
    if date_from:
        sql += " AND date(a.start_at) >= ?"
        params.append(parse_date(date_from).isoformat())
    if date_to:
        sql += " AND date(a.start_at) <= ?"
        params.append(parse_date(date_to).isoformat())
    with service.store.lock:
        rows = [dict(r) for r in service.store.conn.execute(sql, params)]
    by_staff: dict[int, dict] = {}
    for row in rows:
        minutes = int((parse_datetime(row["end_at"])
                       - parse_datetime(row["start_at"])
                       ).total_seconds() // 60)
        entry = by_staff.setdefault(row["staff_id"], {
            "staff_id": row["staff_id"], "staff_name": row["staff_name"],
            "shifts": 0, "minutes": 0, "cost_cents": 0})
        entry["shifts"] += 1
        entry["minutes"] += minutes
        entry["cost_cents"] += row["cost_cents"]
    result = sorted(by_staff.values(), key=lambda e: -e["minutes"])
    for entry in result:
        entry["hours"] = f"{entry['minutes'] / 60:.2f}"
    return result


def equipment_utilization(service, date_from=None, date_to=None) -> list[dict]:
    """Reserved unit-days vs owned capacity over a window.

    The window is [date_from, date_to] inclusive; a missing bound
    falls back to the span covered by reservations (or today when
    there are none). Only reservations overlapping the window count,
    and each contributes only its overlap with the window, clipped
    at the bounds - a reservation outside the window contributes
    nothing. Damage charges are the recorded charges of reservations
    overlapping the window (a charge stays recorded after return or
    repair); lost units likewise.
    """
    from datetime import datetime, time
    with service.store.lock:
        conn = service.store.conn
        equipment = [dict(r) for r in conn.execute(
            "SELECT * FROM equipment ORDER BY name, id")]
        reservations = [dict(r) for r in conn.execute(
            "SELECT * FROM equipment_reservations "
            "WHERE status IN ('reserved', 'checked_out', 'returned', "
            "'damaged', 'lost', 'repaired')")]
    if reservations:
        span_start = min(parse_date(r["start_at"][:10])
                         for r in reservations)
        span_end = max(parse_date(r["end_at"][:10]) for r in reservations)
    else:
        span_start = span_end = date.today()
    window_start_day = parse_date(date_from) if date_from else span_start
    window_end_day = parse_date(date_to) if date_to else span_end
    if window_end_day < window_start_day:
        raise ValidationError("date_to must not precede date_from.")
    window_days = (window_end_day - window_start_day).days + 1
    window_start = datetime.combine(window_start_day, time.min)
    window_end = datetime.combine(window_end_day + timedelta(days=1),
                                  time.min)
    result = []
    for item in equipment:
        mine = []
        unit_days_milli = 0
        for reservation in reservations:
            if reservation["equipment_id"] != item["id"]:
                continue
            start = max(parse_datetime(reservation["start_at"]),
                        window_start)
            end = min(parse_datetime(reservation["end_at"]), window_end)
            if end <= start:
                continue
            mine.append(reservation)
            hours_milli = int((end - start).total_seconds() * 1000 // 3600)
            unit_days_milli += reservation["qty"] * hours_milli // 24
        capacity_milli = item["quantity_total"] * window_days * 1000
        utilization = (round_half_up_div(unit_days_milli * 1000,
                                         capacity_milli)
                       if capacity_milli else 0)
        result.append({
            "equipment_id": item["id"], "name": item["name"],
            "quantity_total": item["quantity_total"],
            "reservations": len(mine),
            "lost_units": sum(r["qty"] for r in mine
                              if r["status"] == "lost"),
            "damage_charges_cents": sum(
                r["damage_charge_cents"] for r in mine
                if r["damage_recorded"]),
            "window_days": window_days,
            "utilization_per_mille": utilization,
            "utilization_percent": f"{utilization / 10:.1f}",
        })
    return result


def quote_conversion(service) -> dict:
    """Accepted vs decided quotes, with the denominator explicit."""
    with service.store.lock:
        rows = service.store.conn.execute(
            "SELECT status, COUNT(*) AS n, "
            "COALESCE(SUM(gross_cents), 0) AS gross "
            "FROM quotes GROUP BY status").fetchall()
    by_status = {r["status"]: {"count": r["n"], "gross_cents": r["gross"]}
                 for r in rows}
    accepted = by_status.get("accepted", {}).get("count", 0)
    decided = accepted + by_status.get("rejected", {}).get("count", 0) \
        + by_status.get("expired", {}).get("count", 0)
    return {
        "by_status": by_status,
        "accepted": accepted,
        "decided": decided,
        "conversion_rate_percent": (
            f"{accepted * 100 / decided:.1f}" if decided else None),
        "note": "Rate is accepted / (accepted + rejected + expired); "
                "open draft/sent quotes are excluded.",
    }


def client_statement(service, client_id) -> dict:
    client = service.get_client(client_id)
    events = []
    for event in service.list_events(client_id=client_id):
        balance = service.event_balance(event["id"])
        events.append({**event, **{
            "amount_due_cents": balance["amount_due_cents"],
            "paid_cents": balance["paid_cents"],
            "balance_cents": balance["balance_cents"]}})
    return {
        "client": client,
        "events": events,
        "total_due_cents": sum(e["amount_due_cents"] for e in events),
        "total_paid_cents": sum(e["paid_cents"] for e in events),
        "total_balance_cents": sum(e["balance_cents"] for e in events),
    }


def vat_summary(service, date_from=None, date_to=None) -> dict:
    """Output VAT on completed events in a period, plus the exact
    split check (net + VAT = gross) for the period totals."""
    net = vat = gross = 0
    count = 0
    for quote in _accepted_quotes(service):
        if quote["event_status"] != "completed":
            continue
        day = quote["start_at"][:10]
        if date_from and day < parse_date(date_from).isoformat():
            continue
        if date_to and day > parse_date(date_to).isoformat():
            continue
        totals = _effective_totals(quote)
        net += totals["net_cents"]
        vat += totals["vat_cents"]
        gross += totals["gross_cents"]
        count += 1
    split_net, split_vat, _ = vat_split(gross)
    return {
        "completed_events": count,
        "net_cents": net, "vat_cents": vat, "gross_cents": gross,
        "net_plus_vat_equals_gross": net + vat == gross,
        "gross_split_check": {"net_cents": split_net, "vat_cents": split_vat},
        "as_of": today_iso(),
    }
