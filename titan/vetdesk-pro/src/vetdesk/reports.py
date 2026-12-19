"""Read-only reports for VetDesk Pro.

Every function takes a :class:`vetdesk.store.Store` as its first argument
and returns plain dicts/lists. Dates are ``YYYY-MM-DD`` strings, datetimes
are ``YYYY-MM-DDTHH:MM`` strings, and money is integer cents. Nothing in
this module writes to the database.
"""

from datetime import date, timedelta

from vetdesk import domain
from vetdesk.errors import ValidationError


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _parse_date(value, field):
    return date.fromisoformat(domain.validate_date(value, field))


def _shift_clamped(day, days):
    """``day + days`` clamped to the representable date range."""
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.max if days > 0 else date.min


def _validate_range(start_date, end_date):
    start = _parse_date(start_date, "start_date")
    end = _parse_date(end_date, "end_date")
    if end < start:
        raise ValidationError("end_date must not be before start_date.")
    return start, end


def _owners_by_id(store):
    return {o["id"]: o for o in store.list_owners(include_archived=True)}


def _pets_by_id(store):
    return {p["id"]: p for p in store.list_pets()}


def _staff_by_id(store):
    return {s["id"]: s for s in store.list_staff()}


def _latest_vaccinations(store):
    """Latest vaccination per (pet_id, vaccine_type), by given date then id."""
    latest = {}
    for vacc in store.list_vaccinations():
        key = (vacc["pet_id"], vacc["vaccine_type"])
        current = latest.get(key)
        if current is None or (vacc["given_date"], vacc["id"]) >= (
            current["given_date"], current["id"]
        ):
            latest[key] = vacc
    return list(latest.values())


def _appointment_date(appointment):
    return appointment["starts_at"][:10]


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def dashboard(store, today):
    """Headline numbers for the clinic dashboard on ``today``.

    ``appointments_today`` counts scheduled/checked-in/in-progress/
    completed appointments today (cancelled and no-show excluded);
    ``appointments_upcoming_7d`` covers tomorrow through today+7 and
    counts active statuses only (scheduled/checked-in/in-progress).
    ``vaccinations_due_30d`` counts boosters due from today through
    today+30 (overdue ones are counted separately, never double-counted).
    ``revenue_30d_cents`` sums payments from the last 30 days including
    today. Arrears are the sum of positive pet balances only.
    """
    today_date = _parse_date(today, "today")
    today_str = today_date.isoformat()

    appointments = store.list_appointments()
    appointments_today = sum(
        1 for a in appointments
        if _appointment_date(a) == today_str
        and a["status"] in ("scheduled", "checked_in", "in_progress",
                            "completed")
    )
    upcoming_end = _shift_clamped(today_date, 7).isoformat()
    appointments_upcoming = sum(
        1 for a in appointments
        if today_str < _appointment_date(a) <= upcoming_end
        and a["status"] in domain.ACTIVE_APPOINTMENT_STATUSES
    )

    pets = store.list_pets()
    active_pet_ids = {p["id"] for p in pets if p.get("status") == "active"}
    due_limit = _shift_clamped(today_date, 30).isoformat()
    vaccinations_overdue = 0
    vaccinations_due_30d = 0
    for vacc in _latest_vaccinations(store):
        if vacc["pet_id"] not in active_pet_ids:
            continue
        if vacc["due_date"] < today_str:
            vaccinations_overdue += 1
        elif vacc["due_date"] <= due_limit:
            vaccinations_due_30d += 1

    total_arrears = 0
    pets_in_arrears = 0
    for pet in pets:
        balance = store.pet_balance_cents(pet["id"])
        if balance > 0:
            total_arrears += balance
            pets_in_arrears += 1

    revenue_start = _shift_clamped(today_date, -29).isoformat()
    revenue_30d = sum(
        p["amount_cents"] for p in store.list_payments()
        if revenue_start <= p["paid_date"] <= today_str
    )

    return {
        "today": today_str,
        "owners": len(store.list_owners()),
        "pets": len(active_pet_ids),
        "pets_active": len(active_pet_ids),
        "staff": len(store.list_staff(active_only=True)),
        "appointments_today": appointments_today,
        "appointments_upcoming_7d": appointments_upcoming,
        "vaccinations_overdue": vaccinations_overdue,
        "vaccinations_due_30d": vaccinations_due_30d,
        "total_arrears_cents": total_arrears,
        "pets_in_arrears": pets_in_arrears,
        "low_stock_items": len(low_stock(store)),
        "revenue_30d_cents": revenue_30d,
    }


# ---------------------------------------------------------------------------
# Vaccinations, arrears, schedule, stock
# ---------------------------------------------------------------------------

def vaccination_due(store, today, within_days=30):
    """Boosters due on or before ``today + within_days`` (overdue included).

    Only the latest vaccination per (pet, vaccine_type) counts, and only
    for active pets. ``days_until_due`` is negative when overdue.
    """
    today_date = _parse_date(today, "today")
    if isinstance(within_days, bool) or not isinstance(within_days, int):
        raise ValidationError("within_days must be a whole number.")
    if within_days < 0:
        raise ValidationError("within_days must not be negative.")
    if within_days > 3650:
        raise ValidationError("within_days must be at most 3650.")
    limit = _shift_clamped(today_date, within_days).isoformat()

    pets = _pets_by_id(store)
    owners = _owners_by_id(store)
    rows = []
    for vacc in _latest_vaccinations(store):
        pet = pets.get(vacc["pet_id"])
        if pet is None or pet.get("status") != "active":
            continue
        if vacc["due_date"] > limit:
            continue
        owner = owners.get(pet["owner_id"]) or {}
        rows.append({
            "vaccination_id": vacc["id"],
            "pet_id": pet["id"],
            "pet_name": pet.get("name", ""),
            "owner_id": pet["owner_id"],
            "owner_name": owner.get("name", ""),
            "vaccine_type": vacc["vaccine_type"],
            "given_date": vacc["given_date"],
            "due_date": vacc["due_date"],
            "days_until_due": (
                date.fromisoformat(vacc["due_date"]) - today_date
            ).days,
            "overdue": vacc["due_date"] < today_date.isoformat(),
        })
    rows.sort(key=lambda r: (r["due_date"], r["pet_name"], r["vaccine_type"]))
    return rows


def arrears(store):
    """Pets owing money, largest balance first."""
    owners = _owners_by_id(store)
    last_payment = {}
    for payment in store.list_payments():
        pet_id = payment["pet_id"]
        if pet_id not in last_payment or payment["paid_date"] > last_payment[pet_id]:
            last_payment[pet_id] = payment["paid_date"]
    rows = []
    for pet in store.list_pets():
        balance = store.pet_balance_cents(pet["id"])
        if balance <= 0:
            continue
        owner = owners.get(pet["owner_id"]) or {}
        rows.append({
            "pet_id": pet["id"],
            "pet_name": pet.get("name", ""),
            "owner_id": pet["owner_id"],
            "owner_name": owner.get("name", ""),
            "balance_cents": balance,
            "last_payment_date": last_payment.get(pet["id"]),
        })
    rows.sort(key=lambda r: (-r["balance_cents"], r["pet_name"]))
    return rows


def schedule(store, date_value):
    """All appointments on one day, enriched with names, by start time."""
    day = domain.validate_date(date_value, "date")
    pets = _pets_by_id(store)
    owners = _owners_by_id(store)
    staff = _staff_by_id(store)
    rows = []
    for appointment in store.list_appointments(date=day):
        pet = pets.get(appointment["pet_id"]) or {}
        owner = owners.get(pet.get("owner_id")) or {}
        member = staff.get(appointment["vet_id"]) or {}
        row = dict(appointment)
        row["pet_name"] = pet.get("name", "")
        row["owner_id"] = pet.get("owner_id")
        row["owner_name"] = owner.get("name", "")
        row["vet_name"] = member.get("name", "")
        rows.append(row)
    rows.sort(key=lambda r: (r["starts_at"], r["id"]))
    return rows


def low_stock(store):
    """Supplies at or below their reorder level, lowest stock first."""
    rows = [
        dict(s) for s in store.list_supplies()
        if s["stock_qty"] <= s["reorder_level"]
    ]
    rows.sort(key=lambda r: (r["stock_qty"], r["name"]))
    return rows


# ---------------------------------------------------------------------------
# Money and workload over a date range
# ---------------------------------------------------------------------------

def revenue(store, start_date, end_date):
    """Payments and non-voided charges between two dates, inclusive.

    ``by_day`` contains one zero-filled entry per day in the range.
    """
    start, end = _validate_range(start_date, end_date)
    if (end - start).days > 3660:
        raise ValidationError("The date range may span at most 3660 days.")
    start_str, end_str = start.isoformat(), end.isoformat()

    by_method = {}
    payments_by_day = {}
    payments_total = 0
    for payment in store.list_payments():
        if start_str <= payment["paid_date"] <= end_str:
            payments_total += payment["amount_cents"]
            by_method[payment["method"]] = (
                by_method.get(payment["method"], 0) + payment["amount_cents"]
            )
            payments_by_day[payment["paid_date"]] = (
                payments_by_day.get(payment["paid_date"], 0)
                + payment["amount_cents"]
            )

    charges_by_day = {}
    charges_total = 0
    for charge in store.list_charges(include_voided=False):
        if start_str <= charge["charge_date"] <= end_str:
            charges_total += charge["total_cents"]
            charges_by_day[charge["charge_date"]] = (
                charges_by_day.get(charge["charge_date"], 0)
                + charge["total_cents"]
            )

    by_day = []
    current = start
    while current <= end:
        key = current.isoformat()
        by_day.append({
            "date": key,
            "payments_cents": payments_by_day.get(key, 0),
            "charges_cents": charges_by_day.get(key, 0),
        })
        if current == end:
            break
        current += timedelta(days=1)

    return {
        "start_date": start_str,
        "end_date": end_str,
        "payments_total_cents": payments_total,
        "charges_total_cents": charges_total,
        "by_method": by_method,
        "by_day": by_day,
    }


def vet_workload(store, start_date, end_date):
    """Per-vet appointment counts by status plus completed visits.

    Every staff member with role ``vet`` appears, even with zero counts.
    Appointments are counted by their start date; visits by visit date.
    """
    start, end = _validate_range(start_date, end_date)
    start_str, end_str = start.isoformat(), end.isoformat()

    appointments = [
        a for a in store.list_appointments()
        if start_str <= _appointment_date(a) <= end_str
    ]
    visits = [
        v for v in store.list_visits()
        if start_str <= v["visit_date"] <= end_str
    ]

    rows = []
    vets = [s for s in store.list_staff() if s.get("role") == "vet"]
    vets.sort(key=lambda s: (s.get("name", ""), s["id"]))
    for vet in vets:
        by_status = {status: 0 for status in domain.APPOINTMENT_STATUSES}
        total = 0
        for appointment in appointments:
            if appointment["vet_id"] == vet["id"]:
                by_status[appointment["status"]] = (
                    by_status.get(appointment["status"], 0) + 1
                )
                total += 1
        completed_visits = sum(
            1 for v in visits if v.get("vet_id") == vet["id"]
        )
        row = {
            "vet_id": vet["id"],
            "vet_name": vet.get("name", ""),
            "appointments_total": total,
            "appointments_by_status": by_status,
            "completed_visits": completed_visits,
        }
        row.update(by_status)
        rows.append(row)
    return rows


def no_show_rate(store, start_date, end_date):
    """No-show rate over finished appointments in the range.

    ``finished = completed + no_show`` and ``rate = no_show / finished``;
    the rate is ``None`` when no appointment finished in the range.
    Cancelled appointments are reported but excluded from the rate.
    """
    start, end = _validate_range(start_date, end_date)
    start_str, end_str = start.isoformat(), end.isoformat()

    counts = {status: 0 for status in domain.APPOINTMENT_STATUSES}
    total = 0
    for appointment in store.list_appointments():
        if start_str <= _appointment_date(a := appointment) <= end_str:
            counts[a["status"]] = counts.get(a["status"], 0) + 1
            total += 1
    finished = counts.get("completed", 0) + counts.get("no_show", 0)
    return {
        "start_date": start_str,
        "end_date": end_str,
        "total": total,
        "scheduled": counts.get("scheduled", 0),
        "checked_in": counts.get("checked_in", 0),
        "in_progress": counts.get("in_progress", 0),
        "completed": counts.get("completed", 0),
        "cancelled": counts.get("cancelled", 0),
        "no_show": counts.get("no_show", 0),
        "finished": finished,
        "rate": (counts.get("no_show", 0) / finished) if finished else None,
    }
