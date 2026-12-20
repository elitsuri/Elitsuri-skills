"""Reports for PhysioDesk Pro. All money in integer agorot, gross.

Every rate report carries its denominator explicitly, so a rate built
on three appointments is never presented like one built on three
hundred.
"""

from __future__ import annotations

from datetime import date, timedelta

from .domain import (
    parse_date,
    progress_percent,
    validate_int,
    validate_working_hours,
    working_minutes,
)
from .errors import ValidationError


def _rows(store, sql, params=()):
    return [dict(row) for row in store.conn.execute(sql, params).fetchall()]


def _scalar(store, sql, params=()):
    row = store.conn.execute(sql, params).fetchone()
    return row[0] if row and row[0] is not None else 0


def _range(date_from, date_to):
    start = parse_date(date_from) if date_from else None
    end = parse_date(date_to) if date_to else None
    if start and end and end < start:
        raise ValidationError("date_to must not be before date_from.")
    return start, end


def dashboard(store, on_date=None) -> dict:
    """Headline numbers for one day (default today)."""
    day = parse_date(on_date) if on_date else date.today()
    day_text = day.isoformat()
    appointments_today = _scalar(
        store,
        "SELECT COUNT(*) FROM appointments WHERE substr(start_at, 1, 10) = ?"
        " AND status IN ('booked', 'checked_in', 'completed')", (day_text,))
    completed_today = _scalar(
        store,
        "SELECT COUNT(*) FROM appointments WHERE substr(start_at, 1, 10) = ?"
        " AND status = 'completed'", (day_text,))
    # Arrears = due and unpaid as of the dashboard day, matching
    # arrears(): a charge due in the future is not yet in arrears.
    # Charges with no due date are due on their creation date.
    arrears_total = _scalar(
        store,
        "SELECT COALESCE(SUM(gross_agorot - paid_agorot), 0) FROM charges"
        " WHERE status IN ('open', 'partial')"
        " AND gross_agorot > paid_agorot"
        " AND COALESCE(due_on, substr(created_at, 1, 10)) <= ?",
        (day_text,))
    return {
        "date": day_text,
        "active_patients": _scalar(
            store, "SELECT COUNT(*) FROM patients WHERE active = 1"),
        "active_plans": _scalar(
            store, "SELECT COUNT(*) FROM plans WHERE status = 'active'"),
        "appointments_today": appointments_today,
        "completed_today": completed_today,
        "waiting_waitlist": _scalar(
            store, "SELECT COUNT(*) FROM waitlist WHERE status = 'waiting'"),
        "arrears_agorot": arrears_total,
        "open_claims": _scalar(
            store,
            "SELECT COUNT(*) FROM claims"
            " WHERE status IN ('draft', 'submitted', 'approved')"),
    }


def schedule(store, date_from, date_to) -> list:
    """Appointments in a date range, with display names."""
    start, end = _range(date_from, date_to)
    if start is None or end is None:
        raise ValidationError("schedule requires date_from and date_to.")
    return _rows(
        store,
        "SELECT a.*, p.name AS patient_name, t.name AS therapist_name,"
        " tt.name AS treatment_name, r.name AS room_name"
        " FROM appointments a"
        " JOIN patients p ON p.id = a.patient_id"
        " JOIN therapists t ON t.id = a.therapist_id"
        " JOIN treatment_types tt ON tt.id = a.treatment_type_id"
        " LEFT JOIN rooms r ON r.id = a.room_id"
        " WHERE substr(a.start_at, 1, 10) BETWEEN ? AND ?"
        " ORDER BY a.start_at, a.id",
        (start.isoformat(), end.isoformat()))


def revenue(store, date_from=None, date_to=None) -> dict:
    """Charged revenue (gross/net/VAT) and cash collected in a period.

    Charges are counted by creation date, payments by payment date;
    refunds are negative payments and reduce collected cash. Void
    charges are excluded from charged revenue.
    """
    start, end = _range(date_from, date_to)

    def bounds(column):
        sql, params = "", []
        if start:
            sql += f" AND substr({column}, 1, 10) >= ?"
            params.append(start.isoformat())
        if end:
            sql += f" AND substr({column}, 1, 10) <= ?"
            params.append(end.isoformat())
        return sql, params

    charge_sql, charge_params = bounds("created_at")
    charged = _rows(
        store,
        "SELECT COALESCE(SUM(gross_agorot), 0) AS gross,"
        " COALESCE(SUM(net_agorot), 0) AS net,"
        " COALESCE(SUM(vat_agorot), 0) AS vat, COUNT(*) AS charges"
        " FROM charges WHERE status != 'void'" + charge_sql, charge_params)[0]
    pay_sql, pay_params = bounds("created_at")
    collected = _scalar(
        store,
        "SELECT COALESCE(SUM(amount_agorot), 0) FROM payments WHERE 1 = 1"
        + pay_sql, pay_params)
    return {
        "date_from": start.isoformat() if start else None,
        "date_to": end.isoformat() if end else None,
        "gross_agorot": charged["gross"],
        "net_agorot": charged["net"],
        "vat_agorot": charged["vat"],
        "charge_count": charged["charges"],
        "collected_agorot": collected,
    }


def revenue_by_month(store) -> list:
    """Monthly charged gross/net/VAT and collected cash.

    Months are the union of charge months and payment months: a
    month with only payments (or only a refund, a negative payment)
    still appears, with zero charged amounts, and vice versa.
    """
    charged = {
        row["month"]: row
        for row in _rows(
            store,
            "SELECT substr(created_at, 1, 7) AS month,"
            " SUM(gross_agorot) AS gross_agorot,"
            " SUM(net_agorot) AS net_agorot,"
            " SUM(vat_agorot) AS vat_agorot, COUNT(*) AS charge_count"
            " FROM charges WHERE status != 'void' GROUP BY month")
    }
    collected = {
        row["month"]: row["collected_agorot"]
        for row in _rows(
            store,
            "SELECT substr(created_at, 1, 7) AS month,"
            " SUM(amount_agorot) AS collected_agorot"
            " FROM payments GROUP BY month")
    }
    result = []
    for month in sorted(set(charged) | set(collected)):
        row = charged.get(month) or {
            "month": month, "gross_agorot": 0, "net_agorot": 0,
            "vat_agorot": 0, "charge_count": 0}
        row = dict(row)
        row["collected_agorot"] = collected.get(month, 0)
        result.append(row)
    return result


def arrears(store, today=None) -> dict:
    """Open balances with aging buckets (by due date, else charge date).

    Only charges already due are in arrears: ``due_on`` must be on or
    before today (charges with no due date are due on their creation
    date). A future-due charge is excluded until its due date, in
    both this report and the dashboard total.
    """
    day = parse_date(today) if today else date.today()
    rows = _rows(
        store,
        "SELECT c.*, p.name AS patient_name FROM charges c"
        " JOIN patients p ON p.id = c.patient_id"
        " WHERE c.status IN ('open', 'partial')"
        " AND c.gross_agorot > c.paid_agorot"
        " AND COALESCE(c.due_on, substr(c.created_at, 1, 10)) <= ?"
        " ORDER BY c.id", (day.isoformat(),))
    buckets = {"0_30": 0, "31_60": 0, "61_90": 0, "over_90": 0}
    items = []
    total = 0
    for row in rows:
        balance = row["gross_agorot"] - row["paid_agorot"]
        reference = row["due_on"] or row["created_at"][:10]
        age_days = max(0, (day - parse_date(reference)).days)
        if age_days <= 30:
            bucket = "0_30"
        elif age_days <= 60:
            bucket = "31_60"
        elif age_days <= 90:
            bucket = "61_90"
        else:
            bucket = "over_90"
        buckets[bucket] += balance
        total += balance
        items.append({
            "charge_id": row["id"],
            "patient_id": row["patient_id"],
            "patient_name": row["patient_name"],
            "description": row["description"],
            "gross_agorot": row["gross_agorot"],
            "paid_agorot": row["paid_agorot"],
            "balance_agorot": balance,
            "due_on": row["due_on"],
            "age_days": age_days,
            "bucket": bucket,
        })
    return {"as_of": day.isoformat(), "total_agorot": total,
            "buckets_agorot": buckets, "items": items}


def therapist_utilization(store, date_from, date_to) -> list:
    """Booked minutes vs scheduled working minutes per therapist.

    Booked minutes count appointments that occupy a slot (booked,
    checked in, completed) starting inside the range.
    """
    start, end = _range(date_from, date_to)
    if start is None or end is None:
        raise ValidationError("utilization requires date_from and date_to.")
    result = []
    for therapist in _rows(store, "SELECT * FROM therapists ORDER BY name, id"):
        hours = validate_working_hours(therapist["working_hours"] or "{}")
        available = working_minutes(hours, start, end)
        booked = _scalar(
            store,
            "SELECT COALESCE(SUM(duration_min), 0) FROM appointments"
            " WHERE therapist_id = ?"
            " AND status IN ('booked', 'checked_in', 'completed')"
            " AND substr(start_at, 1, 10) BETWEEN ? AND ?",
            (therapist["id"], start.isoformat(), end.isoformat()))
        completed = _scalar(
            store,
            "SELECT COUNT(*) FROM appointments WHERE therapist_id = ?"
            " AND status = 'completed'"
            " AND substr(start_at, 1, 10) BETWEEN ? AND ?",
            (therapist["id"], start.isoformat(), end.isoformat()))
        result.append({
            "therapist_id": therapist["id"],
            "therapist_name": therapist["name"],
            "available_minutes": available,
            "booked_minutes": booked,
            "completed_sessions": completed,
            "utilization_pct": (round(booked * 100 / available, 1)
                                if available else None),
        })
    return result


def no_show_report(store, date_from=None, date_to=None) -> dict:
    """No-show and late-cancel rates with an explicit denominator.

    Denominator: appointments that reached an outcome (completed,
    no_show or late_cancel) in the range.
    """
    start, end = _range(date_from, date_to)
    sql = ("SELECT status, COUNT(*) AS n FROM appointments"
           " WHERE status IN ('completed', 'no_show', 'late_cancel')")
    params = []
    if start:
        sql += " AND substr(start_at, 1, 10) >= ?"
        params.append(start.isoformat())
    if end:
        sql += " AND substr(start_at, 1, 10) <= ?"
        params.append(end.isoformat())
    sql += " GROUP BY status"
    counts = {row["status"]: row["n"] for row in _rows(store, sql, params)}
    completed = counts.get("completed", 0)
    no_show = counts.get("no_show", 0)
    late_cancel = counts.get("late_cancel", 0)
    denominator = completed + no_show + late_cancel
    return {
        "completed": completed,
        "no_show": no_show,
        "late_cancel": late_cancel,
        "denominator": denominator,
        "no_show_rate_pct": (round(no_show * 100 / denominator, 1)
                             if denominator else None),
        "late_cancel_rate_pct": (round(late_cancel * 100 / denominator, 1)
                                 if denominator else None),
    }


def plan_outcomes(store) -> dict:
    """Plan completion rate and average pain improvement."""
    counts = {row["status"]: row["n"] for row in _rows(
        store, "SELECT status, COUNT(*) AS n FROM plans GROUP BY status")}
    completed = counts.get("completed", 0)
    cancelled = counts.get("cancelled", 0)
    active = counts.get("active", 0)
    denominator = completed + cancelled
    improvements = [
        row["intake_pain"] - row["latest_pain"]
        for row in _rows(
            store,
            "SELECT intake_pain, latest_pain FROM plans"
            " WHERE intake_pain IS NOT NULL AND latest_pain IS NOT NULL")
    ]
    progresses = []
    for row in _rows(store, "SELECT * FROM plans"):
        value = progress_percent(
            row["intake_pain"], row["goal_pain"], row["latest_pain"],
            row["intake_rom_deg"], row["goal_rom_deg"], row["latest_rom_deg"])
        if value is not None:
            progresses.append(value)
    return {
        "active_plans": active,
        "completed_plans": completed,
        "cancelled_plans": cancelled,
        "completion_denominator": denominator,
        "completion_rate_pct": (round(completed * 100 / denominator, 1)
                                if denominator else None),
        "pain_sample_size": len(improvements),
        "average_pain_improvement": (
            round(sum(improvements) / len(improvements), 2)
            if improvements else None),
        "progress_sample_size": len(progresses),
        "average_progress_pct": (
            round(sum(progresses) / len(progresses), 1) if progresses else None),
    }


def package_liability(store, today=None) -> dict:
    """Value of unredeemed prepaid sessions (a liability, not revenue).

    Each remaining session is valued at the package's average session
    price (price / total sessions), rounded per package. Expired
    packages are reported separately.
    """
    day = parse_date(today) if today else date.today()
    items = []
    total = 0
    expired_value = 0
    for row in _rows(
            store,
            "SELECT pk.*, p.name AS patient_name FROM packages pk"
            " JOIN patients p ON p.id = pk.patient_id"
            " WHERE pk.active = 1 ORDER BY pk.id"):
        remaining = max(0, row["total_sessions"] - row["used_sessions"])
        if remaining == 0:
            continue
        value = round(row["price_agorot"] * remaining / row["total_sessions"])
        expired = bool(row["expires_on"]
                       and parse_date(row["expires_on"]) < day)
        items.append({
            "package_id": row["id"],
            "patient_name": row["patient_name"],
            "name": row["name"],
            "remaining_sessions": remaining,
            "value_agorot": value,
            "expires_on": row["expires_on"],
            "expired": expired,
        })
        if expired:
            expired_value += value
        else:
            total += value
    return {"as_of": day.isoformat(), "liability_agorot": total,
            "expired_value_agorot": expired_value, "items": items}


def claims_summary(store) -> dict:
    """Claim counts and amounts by status."""
    rows = _rows(store, "SELECT * FROM claims ORDER BY id")
    by_status = {}
    for claim in rows:
        plan = _rows(store, "SELECT used_sessions FROM plans WHERE id = ?",
                     (claim["plan_id"],))
        used = plan[0]["used_sessions"] if plan else 0
        amount = min(used, claim["sessions_approved"]) * claim["rate_agorot"]
        bucket = by_status.setdefault(
            claim["status"], {"count": 0, "amount_agorot": 0})
        bucket["count"] += 1
        bucket["amount_agorot"] += amount
    return {"total_claims": len(rows), "by_status": by_status}


def recall_list(store, no_visit_days=14, today=None) -> list:
    """Active-plan patients with no completed/booked visit recently.

    A patient is listed when their plan is active and their most
    recent appointment (any occupying status) is at least
    ``no_visit_days`` ago, or they have never had an appointment
    under the plan and the plan started that long ago.
    """
    no_visit_days = validate_int(no_visit_days, "no_visit_days",
                                 minimum=1, maximum=3650)
    day = parse_date(today) if today else date.today()
    cutoff = day - timedelta(days=no_visit_days)
    result = []
    for plan in _rows(
            store,
            "SELECT pl.*, p.name AS patient_name, p.phone AS patient_phone"
            " FROM plans pl JOIN patients p ON p.id = pl.patient_id"
            " WHERE pl.status = 'active' AND p.active = 1 ORDER BY pl.id"):
        last = _rows(
            store,
            "SELECT MAX(substr(start_at, 1, 10)) AS last_visit"
            " FROM appointments WHERE plan_id = ?"
            " AND status IN ('booked', 'checked_in', 'completed')",
            (plan["id"],))[0]["last_visit"]
        reference = last or plan["started_on"]
        if reference and parse_date(reference) <= cutoff:
            result.append({
                "plan_id": plan["id"],
                "patient_id": plan["patient_id"],
                "patient_name": plan["patient_name"],
                "patient_phone": plan["patient_phone"],
                "diagnosis": plan["diagnosis"],
                "last_visit": last,
                "days_since_visit": (
                    (day - parse_date(last)).days if last else None),
                "remaining_sessions": max(
                    0, plan["prescribed_sessions"] - plan["used_sessions"]),
            })
    return result


def plans_expiring(store, within_days=14, today=None) -> list:
    """Active plans expiring within the next ``within_days`` days."""
    within_days = validate_int(within_days, "within_days",
                               minimum=0, maximum=3650)
    day = parse_date(today) if today else date.today()
    horizon = day + timedelta(days=within_days)
    return _rows(
        store,
        "SELECT pl.*, p.name AS patient_name FROM plans pl"
        " JOIN patients p ON p.id = pl.patient_id"
        " WHERE pl.status = 'active' AND pl.expires_on IS NOT NULL"
        " AND pl.expires_on BETWEEN ? AND ? ORDER BY pl.expires_on, pl.id",
        (day.isoformat(), horizon.isoformat()))


def patient_statement(store, patient_id) -> dict:
    """Charges, payments and balance for one patient."""
    patient_id = validate_int(patient_id, "patient_id",
                              minimum=1, maximum=10**9)
    patient = _rows(store, "SELECT * FROM patients WHERE id = ?",
                    (patient_id,))
    if not patient:
        from .errors import NotFoundError
        raise NotFoundError(f"patient {patient_id} does not exist.")
    charges = _rows(
        store,
        "SELECT * FROM charges WHERE patient_id = ? ORDER BY id",
        (patient_id,))
    payments = _rows(
        store,
        "SELECT pay.* FROM payments pay JOIN charges c"
        " ON c.id = pay.charge_id WHERE c.patient_id = ? ORDER BY pay.id",
        (patient_id,))
    total_charged = sum(c["gross_agorot"] for c in charges
                        if c["status"] != "void")
    total_paid = sum(p["amount_agorot"] for p in payments)
    return {
        "patient": patient[0],
        "charges": charges,
        "payments": payments,
        "total_charged_agorot": total_charged,
        "total_paid_agorot": total_paid,
        "balance_agorot": total_charged - total_paid,
    }


def adherence_summary(store, patient_id=None) -> list:
    """Home-exercise adherence per program item."""
    sql = ("SELECT pi.id AS program_item_id, hp.id AS program_id,"
           " hp.name AS program_name, p.name AS patient_name,"
           " e.name AS exercise_name,"
           " COALESCE(SUM(al.done_sessions), 0) AS done_sessions,"
           " COALESCE(SUM(al.prescribed_sessions), 0) AS prescribed_sessions"
           " FROM program_items pi"
           " JOIN home_programs hp ON hp.id = pi.program_id"
           " JOIN patients p ON p.id = hp.patient_id"
           " JOIN exercises e ON e.id = pi.exercise_id"
           " LEFT JOIN adherence_logs al ON al.program_item_id = pi.id")
    params = []
    if patient_id is not None:
        sql += " WHERE hp.patient_id = ?"
        params.append(validate_int(patient_id, "patient_id",
                                   minimum=1, maximum=10**9))
    sql += " GROUP BY pi.id ORDER BY pi.id"
    result = _rows(store, sql, params)
    for row in result:
        row["adherence_pct"] = (
            round(row["done_sessions"] * 100 / row["prescribed_sessions"], 1)
            if row["prescribed_sessions"] else None)
    return result

