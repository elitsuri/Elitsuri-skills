"""Read-only reports for CleaningDesk Pro.

Every function returns plain JSON-serializable dicts/lists and leaves all
money in integer cents; presentation layers format money for humans.

Conventions (chosen where the SPEC leaves a window or population open, and
documented here so callers can rely on them):

- Date ranges are inclusive on both ends and are matched against a job's
  ``scheduled_date`` unless a report says otherwise.
- "Next 7 days" on the dashboard is the 7-day window ``[today, today+7)``
  (today plus the following six days). Cancelled jobs never count as
  upcoming work.
- The 30-day completion rate covers ``[today-29, today]`` and divides
  completed jobs by non-cancelled jobs in that window; it is ``None``
  when the denominator is zero.
- The 90-day inspection average covers jobs scheduled in
  ``[today-89, today]``; it is ``None`` when there are no inspections.
- Outstanding money is ``total_cents - payments`` over non-void charges.
  A charge due today is not yet overdue; overdue means ``due_date < today``.
- Dashboard entity counts (clients/sites/cleaners) are totals, while the
  low-stock count only considers active supplies.
"""

from __future__ import annotations

from datetime import date, timedelta

from .domain import parse_date
from .errors import NotFoundError, ValidationError

__all__ = [
    "dashboard",
    "schedule",
    "cleaner_workload",
    "revenue_by_month",
    "arrears",
    "site_profitability",
    "quality",
    "client_statement",
]


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------

def _today(value) -> date:
    """Resolve an optional today argument (None, date, or ISO string)."""
    if value is None:
        return date.today()
    return date.fromisoformat(parse_date(value))


def _range(date_from, date_to) -> tuple[date, date]:
    """Validate an inclusive date range, returning date objects."""
    start = date.fromisoformat(parse_date(date_from))
    end = date.fromisoformat(parse_date(date_to))
    if end < start:
        raise ValidationError("date_to must not be before date_from")
    return start, end


def _scalar(store, sql, params=()):
    """Return the first column of the first row, defaulting to 0."""
    row = store.one(sql, params)
    if not row:
        return 0
    value = next(iter(row.values()))
    return 0 if value is None else value


def _round_half_up_div(numerator: int, denominator: int) -> int:
    """Integer division rounding halves up; inputs are non-negative here."""
    return (numerator + denominator // 2) // denominator


# Outstanding per charge, reused by several reports. Payments are summed in
# a correlated subquery so charges without payments still appear.
_OUTSTANDING_SQL = (
    "c.total_cents - COALESCE("
    "(SELECT SUM(p.amount_cents) FROM payments p WHERE p.charge_id = c.id), 0)"
)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def dashboard(store, today=None) -> dict:
    """Headline counts and money for the home screen.

    Returns a flat dict; the same values are also grouped under ``counts``
    and ``money`` for callers that prefer nested access.
    """
    day = _today(today)
    today_iso = day.isoformat()
    week_end = (day + timedelta(days=7)).isoformat()  # exclusive
    month_prefix = today_iso[:7]
    completion_start = (day - timedelta(days=29)).isoformat()
    inspection_start = (day - timedelta(days=89)).isoformat()

    counts = {
        "clients": _scalar(store, "SELECT COUNT(*) AS n FROM clients"),
        "sites": _scalar(store, "SELECT COUNT(*) AS n FROM sites"),
        "cleaners": _scalar(store, "SELECT COUNT(*) AS n FROM cleaners"),
        "jobs_today": _scalar(
            store,
            "SELECT COUNT(*) AS n FROM jobs "
            "WHERE scheduled_date = ? AND status != 'cancelled'",
            (today_iso,),
        ),
        "jobs_next_7_days": _scalar(
            store,
            "SELECT COUNT(*) AS n FROM jobs "
            "WHERE scheduled_date >= ? AND scheduled_date < ? "
            "AND status != 'cancelled'",
            (today_iso, week_end),
        ),
        "unassigned_next_7_days": _scalar(
            store,
            "SELECT COUNT(*) AS n FROM jobs "
            "WHERE scheduled_date >= ? AND scheduled_date < ? "
            "AND status != 'cancelled' AND cleaner_id IS NULL",
            (today_iso, week_end),
        ),
        "open_issues": _scalar(
            store,
            "SELECT COUNT(*) AS n FROM issues WHERE status = 'open'",
        ),
        "low_stock_count": _scalar(
            store,
            "SELECT COUNT(*) AS n FROM supplies "
            "WHERE active = 1 AND stock_qty <= reorder_level",
        ),
    }

    money = {
        "outstanding_cents": _scalar(
            store,
            f"SELECT COALESCE(SUM({_OUTSTANDING_SQL}), 0) AS n "
            "FROM charges c WHERE c.status != 'void'",
        ),
        "overdue_cents": _scalar(
            store,
            f"SELECT COALESCE(SUM({_OUTSTANDING_SQL}), 0) AS n "
            "FROM charges c WHERE c.status != 'void' AND c.due_date < ?",
            (today_iso,),
        ),
        "revenue_this_month_cents": _scalar(
            store,
            "SELECT COALESCE(SUM(amount_cents), 0) AS n FROM payments "
            "WHERE substr(paid_date, 1, 7) = ?",
            (month_prefix,),
        ),
        "billed_this_month_cents": _scalar(
            store,
            "SELECT COALESCE(SUM(total_cents), 0) AS n FROM charges "
            "WHERE status != 'void' AND substr(issued_date, 1, 7) = ?",
            (month_prefix,),
        ),
    }

    completion_row = store.one(
        "SELECT "
        "COALESCE(SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END), 0) "
        "AS completed, COUNT(*) AS total "
        "FROM jobs WHERE scheduled_date >= ? AND scheduled_date <= ? "
        "AND status != 'cancelled'",
        (completion_start, today_iso),
    ) or {"completed": 0, "total": 0}
    if completion_row["total"]:
        completion_rate = completion_row["completed"] / completion_row["total"]
    else:
        completion_rate = None

    inspection_row = store.one(
        "SELECT AVG(i.score) AS avg_score FROM inspections i "
        "JOIN jobs j ON j.id = i.job_id "
        "WHERE j.scheduled_date >= ? AND j.scheduled_date <= ?",
        (inspection_start, today_iso),
    ) or {"avg_score": None}
    avg_score = inspection_row["avg_score"]
    avg_score = float(avg_score) if avg_score is not None else None

    result = {"today": today_iso}
    result.update(counts)
    result.update(money)
    result["completion_rate_30d"] = completion_rate
    result["avg_inspection_score_90d"] = avg_score
    result["counts"] = counts
    result["money"] = money
    return result


# ---------------------------------------------------------------------------
# Schedule and workload
# ---------------------------------------------------------------------------

def schedule(store, date_from, date_to) -> list:
    """Jobs in the inclusive range, enriched with display names.

    All statuses are included (a cancelled job is still information on a
    schedule); ``cleaner_name`` is ``None`` for unassigned jobs.
    """
    start, end = _range(date_from, date_to)
    return store.all(
        "SELECT j.*, s.name AS site_name, s.client_id AS client_id, "
        "cl.name AS client_name, cr.name AS cleaner_name "
        "FROM jobs j "
        "JOIN sites s ON s.id = j.site_id "
        "JOIN clients cl ON cl.id = s.client_id "
        "LEFT JOIN cleaners cr ON cr.id = j.cleaner_id "
        "WHERE j.scheduled_date >= ? AND j.scheduled_date <= ? "
        "ORDER BY j.scheduled_date, j.start_time, j.id",
        (start.isoformat(), end.isoformat()),
    )


def cleaner_workload(store, date_from, date_to) -> list:
    """Per-cleaner load in the inclusive range.

    Every cleaner appears, even with no jobs, so idle capacity is visible.
    Cancelled jobs contribute nothing. ``utilization`` is assigned minutes
    divided by ``max_daily_minutes * days_in_range`` (``None`` when the
    cleaner's daily cap is zero).
    """
    start, end = _range(date_from, date_to)
    days = (end - start).days + 1
    rows = store.all(
        "SELECT cr.id AS cleaner_id, cr.name AS cleaner_name, "
        "cr.max_daily_minutes AS max_daily_minutes, "
        "COUNT(j.id) AS jobs, "
        "COALESCE(SUM(j.duration_minutes), 0) AS minutes, "
        "COALESCE(SUM(CASE WHEN j.status = 'completed' THEN 1 ELSE 0 END), 0) "
        "AS completed "
        "FROM cleaners cr "
        "LEFT JOIN jobs j ON j.cleaner_id = cr.id "
        "AND j.scheduled_date >= ? AND j.scheduled_date <= ? "
        "AND j.status != 'cancelled' "
        "GROUP BY cr.id, cr.name, cr.max_daily_minutes "
        "ORDER BY cr.name, cr.id",
        (start.isoformat(), end.isoformat()),
    )
    result = []
    for row in rows:
        capacity = row["max_daily_minutes"] * days
        result.append(
            {
                "cleaner_id": row["cleaner_id"],
                "cleaner_name": row["cleaner_name"],
                "jobs": row["jobs"],
                "minutes": row["minutes"],
                "completed": row["completed"],
                "days": days,
                "max_daily_minutes": row["max_daily_minutes"],
                "capacity_minutes": capacity,
                "utilization": (row["minutes"] / capacity) if capacity else None,
            }
        )
    return result


# ---------------------------------------------------------------------------
# Revenue and arrears
# ---------------------------------------------------------------------------

def revenue_by_month(store, months=12, today=None) -> list:
    """Billed vs collected per month, oldest first, zero-filled.

    The window ends with today's month and spans ``months`` calendar
    months. Billed is non-void charge totals by ``issued_date``;
    collected is payments by ``paid_date``.
    """
    if isinstance(months, bool) or not isinstance(months, int):
        raise ValidationError("months must be an integer")
    if months < 1 or months > 120:
        raise ValidationError("months must be between 1 and 120")
    day = _today(today)

    # Build the month keys oldest-first by walking back from today's month.
    keys = []
    year, month = day.year, day.month
    for _ in range(months):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    keys.reverse()

    billed = {
        row["month"]: row["total"]
        for row in store.all(
            "SELECT substr(issued_date, 1, 7) AS month, "
            "COALESCE(SUM(total_cents), 0) AS total FROM charges "
            "WHERE status != 'void' AND substr(issued_date, 1, 7) >= ? "
            "AND substr(issued_date, 1, 7) <= ? GROUP BY month",
            (keys[0], keys[-1]),
        )
    }
    collected = {
        row["month"]: row["total"]
        for row in store.all(
            "SELECT substr(paid_date, 1, 7) AS month, "
            "COALESCE(SUM(amount_cents), 0) AS total FROM payments "
            "WHERE substr(paid_date, 1, 7) >= ? "
            "AND substr(paid_date, 1, 7) <= ? GROUP BY month",
            (keys[0], keys[-1]),
        )
    }
    return [
        {
            "month": key,
            "billed_cents": billed.get(key, 0),
            "collected_cents": collected.get(key, 0),
        }
        for key in keys
    ]


# Bucket name -> inclusive (min, max) days past due; None means unbounded.
_ARREARS_BUCKETS = (
    ("current", None, 0),
    ("1_30", 1, 30),
    ("31_60", 31, 60),
    ("61_90", 61, 90),
    ("over_90", 91, None),
)


def arrears(store, today=None) -> dict:
    """Outstanding charges grouped by how far past due they are.

    Buckets are ``current`` (not yet due, including due today), ``1_30``,
    ``31_60``, ``61_90`` and ``over_90`` days past due; boundaries are
    inclusive, so exactly 30 days past due lands in ``1_30``. Each charge
    in the ``charges`` list carries ``paid_cents``, ``outstanding_cents``
    and ``days_overdue`` (never negative). Fully paid and void charges
    are excluded.
    """
    day = _today(today)
    rows = store.all(
        "SELECT c.*, cl.name AS client_name, "
        "COALESCE((SELECT SUM(p.amount_cents) FROM payments p "
        "WHERE p.charge_id = c.id), 0) AS paid_cents "
        "FROM charges c JOIN clients cl ON cl.id = c.client_id "
        "WHERE c.status != 'void' "
        "ORDER BY c.due_date, c.id"
    )
    buckets = {
        name: {"count": 0, "outstanding_cents": 0}
        for name, _lo, _hi in _ARREARS_BUCKETS
    }
    charges = []
    for row in rows:
        outstanding = row["total_cents"] - row["paid_cents"]
        if outstanding <= 0:
            continue
        due = date.fromisoformat(row["due_date"])
        days_past_due = (day - due).days
        for name, lo, hi in _ARREARS_BUCKETS:
            if (lo is None or days_past_due >= lo) and (
                hi is None or days_past_due <= hi
            ):
                buckets[name]["count"] += 1
                buckets[name]["outstanding_cents"] += outstanding
                break
        entry = dict(row)
        entry["outstanding_cents"] = outstanding
        entry["days_overdue"] = max(0, days_past_due)
        charges.append(entry)

    result = {"today": day.isoformat(), "buckets": buckets}
    # Also expose each bucket at the top level for flat access.
    result.update(buckets)
    result["charges"] = charges
    result["total_count"] = len(charges)
    result["total_outstanding_cents"] = sum(
        entry["outstanding_cents"] for entry in charges
    )
    return result


# ---------------------------------------------------------------------------
# Site profitability
# ---------------------------------------------------------------------------

def site_profitability(store, date_from, date_to) -> list:
    """Profit per site for jobs scheduled in the inclusive range.

    Every site appears, even with no activity. Revenue is net of VAT:
    ``net_cents - discount_cents`` summed over non-void charges for
    completed jobs in range (matched by the job's scheduled date, not
    the charge's issue date).  VAT collected on top of the net amount
    is owed to the tax authority, not earned, so the VAT-inclusive
    charge total is never revenue.  Labor is charged per completed job as
    ``duration_minutes * hourly_rate_cents / 60`` rounded half-up to whole
    cents per job; unassigned jobs cost no labor. Supply cost values net
    consumption (negative movement deltas, net of returns) linked to
    completed jobs in range at each supply's current unit cost.
    """
    start, end = _range(date_from, date_to)
    start_iso, end_iso = start.isoformat(), end.isoformat()

    sites = store.all(
        "SELECT s.id AS site_id, s.name AS site_name, "
        "s.client_id AS client_id, cl.name AS client_name "
        "FROM sites s JOIN clients cl ON cl.id = s.client_id "
        "ORDER BY s.name, s.id"
    )

    completed = store.all(
        "SELECT j.site_id AS site_id, j.duration_minutes AS duration_minutes, "
        "cr.hourly_rate_cents AS hourly_rate_cents "
        "FROM jobs j LEFT JOIN cleaners cr ON cr.id = j.cleaner_id "
        "WHERE j.status = 'completed' "
        "AND j.scheduled_date >= ? AND j.scheduled_date <= ?",
        (start_iso, end_iso),
    )
    labor = {}
    completed_counts = {}
    for row in completed:
        site_id = row["site_id"]
        completed_counts[site_id] = completed_counts.get(site_id, 0) + 1
        rate = row["hourly_rate_cents"] or 0
        cost = _round_half_up_div(row["duration_minutes"] * rate, 60)
        labor[site_id] = labor.get(site_id, 0) + cost

    revenue = {
        row["site_id"]: row["total"]
        for row in store.all(
            "SELECT j.site_id AS site_id, "
            "COALESCE(SUM(c.net_cents - c.discount_cents), 0) AS total "
            "FROM charges c JOIN jobs j ON j.id = c.job_id "
            "WHERE c.status != 'void' AND j.status = 'completed' "
            "AND j.scheduled_date >= ? AND j.scheduled_date <= ? "
            "GROUP BY j.site_id",
            (start_iso, end_iso),
        )
    }

    supply_cost = {
        row["site_id"]: row["total"]
        for row in store.all(
            "SELECT j.site_id AS site_id, "
            "COALESCE(SUM(-m.delta * s.unit_cost_cents), 0) AS total "
            "FROM supply_movements m "
            "JOIN supplies s ON s.id = m.supply_id "
            "JOIN jobs j ON j.id = m.job_id "
            "WHERE j.status = 'completed' "
            "AND j.scheduled_date >= ? AND j.scheduled_date <= ? "
            "GROUP BY j.site_id",
            (start_iso, end_iso),
        )
    }

    result = []
    for site in sites:
        site_id = site["site_id"]
        rev = revenue.get(site_id, 0)
        lab = labor.get(site_id, 0)
        sup = supply_cost.get(site_id, 0)
        result.append(
            {
                "site_id": site_id,
                "site_name": site["site_name"],
                "client_id": site["client_id"],
                "client_name": site["client_name"],
                "completed_jobs": completed_counts.get(site_id, 0),
                "revenue_cents": rev,
                "labor_cost_cents": lab,
                "supply_cost_cents": sup,
                "profit_cents": rev - lab - sup,
            }
        )
    return result


# ---------------------------------------------------------------------------
# Quality
# ---------------------------------------------------------------------------

def quality(store, date_from, date_to) -> dict:
    """Inspection quality for jobs scheduled in the inclusive range.

    ``avg_score`` is ``None`` with no inspections. Per-cleaner rows use
    the job's assigned cleaner (``cleaner_id``/``cleaner_name`` are
    ``None`` for unassigned jobs). ``low_scores`` lists inspections
    scoring under 70, worst first.
    """
    start, end = _range(date_from, date_to)
    params = (start.isoformat(), end.isoformat())
    base = (
        "FROM inspections i JOIN jobs j ON j.id = i.job_id "
        "WHERE j.scheduled_date >= ? AND j.scheduled_date <= ?"
    )

    summary = store.one(
        f"SELECT COUNT(*) AS n, AVG(i.score) AS avg_score {base}", params
    ) or {"n": 0, "avg_score": None}

    per_cleaner = [
        {
            "cleaner_id": row["cleaner_id"],
            "cleaner_name": row["cleaner_name"],
            "inspections": row["n"],
            "avg_score": float(row["avg_score"]),
        }
        for row in store.all(
            "SELECT j.cleaner_id AS cleaner_id, cr.name AS cleaner_name, "
            "COUNT(*) AS n, AVG(i.score) AS avg_score "
            "FROM inspections i JOIN jobs j ON j.id = i.job_id "
            "LEFT JOIN cleaners cr ON cr.id = j.cleaner_id "
            "WHERE j.scheduled_date >= ? AND j.scheduled_date <= ? "
            "GROUP BY j.cleaner_id, cr.name "
            "ORDER BY cr.name IS NULL, cr.name, j.cleaner_id",
            params,
        )
    ]

    per_site = [
        {
            "site_id": row["site_id"],
            "site_name": row["site_name"],
            "inspections": row["n"],
            "avg_score": float(row["avg_score"]),
        }
        for row in store.all(
            "SELECT j.site_id AS site_id, s.name AS site_name, "
            "COUNT(*) AS n, AVG(i.score) AS avg_score "
            "FROM inspections i JOIN jobs j ON j.id = i.job_id "
            "JOIN sites s ON s.id = j.site_id "
            "WHERE j.scheduled_date >= ? AND j.scheduled_date <= ? "
            "GROUP BY j.site_id, s.name ORDER BY s.name, j.site_id",
            params,
        )
    ]

    low_scores = store.all(
        "SELECT i.*, j.scheduled_date AS scheduled_date, "
        "j.site_id AS site_id, s.name AS site_name, "
        "j.cleaner_id AS cleaner_id, cr.name AS cleaner_name "
        "FROM inspections i JOIN jobs j ON j.id = i.job_id "
        "JOIN sites s ON s.id = j.site_id "
        "LEFT JOIN cleaners cr ON cr.id = j.cleaner_id "
        "WHERE j.scheduled_date >= ? AND j.scheduled_date <= ? "
        "AND i.score < 70 ORDER BY i.score, i.id",
        params,
    )

    avg = summary["avg_score"]
    return {
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "inspection_count": summary["n"],
        "count": summary["n"],
        "avg_score": float(avg) if avg is not None else None,
        "per_cleaner": per_cleaner,
        "per_site": per_site,
        "low_scores": low_scores,
    }


# ---------------------------------------------------------------------------
# Client statement
# ---------------------------------------------------------------------------

def client_statement(store, client_id) -> dict:
    """Full billing statement for one client.

    All charges are listed (void ones included for the audit trail, but
    excluded from totals), each with its payments, ``paid_cents`` and
    ``outstanding_cents``. Raises NotFoundError for an unknown client.
    """
    client = store.one("SELECT * FROM clients WHERE id = ?", (client_id,))
    if client is None:
        raise NotFoundError(f"client {client_id} not found")

    charge_rows = store.all(
        "SELECT * FROM charges WHERE client_id = ? "
        "ORDER BY issued_date, id",
        (client_id,),
    )
    payments_by_charge = {}
    for payment in store.all(
        "SELECT p.* FROM payments p JOIN charges c ON c.id = p.charge_id "
        "WHERE c.client_id = ? ORDER BY p.paid_date, p.id",
        (client_id,),
    ):
        payments_by_charge.setdefault(payment["charge_id"], []).append(payment)

    charges = []
    billed = 0
    paid_total = 0
    for row in charge_rows:
        payments = payments_by_charge.get(row["id"], [])
        paid = sum(p["amount_cents"] for p in payments)
        entry = dict(row)
        entry["payments"] = payments
        entry["paid_cents"] = paid
        entry["outstanding_cents"] = (
            0 if row["status"] == "void" else row["total_cents"] - paid
        )
        charges.append(entry)
        if row["status"] != "void":
            billed += row["total_cents"]
            paid_total += paid

    totals = {
        "charge_count": len(charges),
        "billed_cents": billed,
        "paid_cents": paid_total,
        "outstanding_cents": billed - paid_total,
    }
    return {
        "client": client,
        "charges": charges,
        "totals": totals,
        "total_billed_cents": billed,
        "total_paid_cents": paid_total,
        "total_outstanding_cents": billed - paid_total,
    }
