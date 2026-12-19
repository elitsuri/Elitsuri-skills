"""Read-only reporting for HotelDesk Pro.

All functions accept either a ``HotelService`` (preferred) or a bare
``Store``.  Money is integer cents everywhere.  Report date ranges are
inclusive on both ends: ``occupancy_report(svc, "2026-01-01",
"2026-01-01")`` covers exactly one night.  A reservation covers a night
``d`` when ``check_in <= d < check_out`` (half-open stay semantics).
"""

from __future__ import annotations

import re
from datetime import date, timedelta

try:  # Use the shared error type when the package is complete.
    from .errors import ValidationError
except Exception:  # pragma: no cover - standalone fallback
    class ValidationError(Exception):
        """Raised for invalid report arguments."""


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SOLD_STATUSES = ("reserved", "checked_in", "checked_out")
_MAX_RANGE_DAYS = 366


# --------------------------------------------------------------------------
# Small shared helpers
# --------------------------------------------------------------------------

def _store_of(service_or_store):
    """Return the underlying store for a service or a bare store."""
    store = getattr(service_or_store, "store", None)
    if store is not None:
        return store
    if hasattr(service_or_store, "all") or hasattr(service_or_store, "execute"):
        return service_or_store
    raise ValidationError("expected a HotelService or Store instance")


def _rows(store, sql, params=()):
    """Run a query through the store helper and return plain dicts."""
    if hasattr(store, "all"):
        result = store.all(sql, params)
    else:  # pragma: no cover - minimal store fallback
        result = store.execute(sql, params).fetchall()
    return [dict(row) for row in result]


def _one(store, sql, params=()):
    rows = _rows(store, sql, params)
    return rows[0] if rows else None


def _validate_date(value, field):
    """Strict ISO date validation; returns a ``datetime.date``."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValidationError(f"{field} must be an ISO date (YYYY-MM-DD)")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date") from None
    if not 2000 <= parsed.year <= 2100:
        raise ValidationError(f"{field} year must be between 2000 and 2100")
    return parsed


def _resolve_date(value, field="date"):
    if value is None:
        return date.today()
    return _validate_date(value, field)


def _validate_range(start, end):
    first = _validate_date(start, "start")
    last = _validate_date(end, "end")
    if last < first:
        raise ValidationError("end must not be before start")
    if (last - first).days + 1 > _MAX_RANGE_DAYS:
        raise ValidationError("date range must not exceed 366 days")
    return first, last


def _round_half_up_ratio(numerator, denominator):
    """Integer ``numerator / denominator`` rounded half up (both >= 0)."""
    if denominator <= 0:
        return 0
    return (2 * numerator + denominator) // (2 * denominator)


def _nightly_rate_cents(service_or_store, store, room_type_id, night_iso):
    """Nightly rate via the service when available, else direct SQL.

    The SQL path mirrors the service contract: the highest-priority rate
    rule covering the night wins, ties go to the highest rule id, and the
    room type base rate is the fallback.
    """
    method = getattr(service_or_store, "nightly_rate_cents", None)
    if callable(method):
        return int(method(room_type_id, night_iso))
    rule = _one(
        store,
        "SELECT nightly_rate_cents FROM rate_rules "
        "WHERE room_type_id = ? AND start_date <= ? AND end_date >= ? "
        "ORDER BY priority DESC, id DESC LIMIT 1",
        (room_type_id, night_iso, night_iso),
    )
    if rule is not None:
        return int(rule["nightly_rate_cents"])
    room_type = _one(
        store,
        "SELECT base_rate_cents FROM room_types WHERE id = ?",
        (room_type_id,),
    )
    if room_type is None:
        raise ValidationError(f"room type {room_type_id} not found")
    return int(room_type["base_rate_cents"])


def _sold_reservations(store, first, last):
    """Reservations in a sold status overlapping nights [first, last]."""
    placeholders = ", ".join("?" for _ in _SOLD_STATUSES)
    return _rows(
        store,
        "SELECT r.id, r.room_id, r.check_in, r.check_out, r.status, "
        "r.channel, r.total_room_cents, rm.room_type_id "
        "FROM reservations r JOIN rooms rm ON rm.id = r.room_id "
        f"WHERE r.status IN ({placeholders}) "
        "AND r.check_in <= ? AND r.check_out > ? "
        "ORDER BY r.id",
        (*_SOLD_STATUSES, last.isoformat(), first.isoformat()),
    )


_STATUS_PRIORITY = {"checked_in": 0, "reserved": 1, "checked_out": 2}


def _deduped_room_nights(reservations, first, last):
    """Map ``(room_id, night_iso)`` to one reservation per room-night.

    Overlapping sold reservations for the same room and night (for
    example a checked-out stay overlapped by a later reserved stay in
    imported data) must not push occupancy above 100% or double-count
    revenue: each room-night counts once.  When several reservations
    cover the same room-night, a checked-in stay wins over a reserved
    one, which wins over a checked-out one; ties go to the lowest id.
    """
    chosen = {}
    for reservation in reservations:
        night = max(first, _validate_date(reservation["check_in"], "check_in"))
        last_night = min(
            last,
            _validate_date(reservation["check_out"], "check_out")
            - timedelta(days=1),
        )
        priority = (
            _STATUS_PRIORITY.get(reservation["status"], 3),
            int(reservation["id"]),
        )
        while night <= last_night:
            key = (int(reservation["room_id"]), night.isoformat())
            current = chosen.get(key)
            if current is None or priority < current[0]:
                chosen[key] = (priority, reservation)
            night += timedelta(days=1)
    return {key: reservation for key, (_priority, reservation) in chosen.items()}


def _balances(store):
    """Per-reservation folio balances for checked-out reservations."""
    return _rows(
        store,
        "SELECT r.id AS reservation_id, r.check_out, "
        "g.full_name AS guest_name, rm.number AS room_number, "
        "COALESCE((SELECT SUM(amount_cents) FROM charges c "
        "          WHERE c.reservation_id = r.id AND c.voided = 0), 0) "
        "- COALESCE((SELECT SUM(amount_cents) FROM payments p "
        "            WHERE p.reservation_id = r.id AND p.voided = 0), 0) "
        "AS balance_cents "
        "FROM reservations r "
        "JOIN guests g ON g.id = r.guest_id "
        "JOIN rooms rm ON rm.id = r.room_id "
        "WHERE r.status = 'checked_out' "
        "ORDER BY balance_cents DESC, r.id ASC",
    )


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------

def dashboard(service, on_date=None):
    """Operational snapshot for one date (default: today).

    ``occupied_tonight`` counts distinct rooms with a reserved or
    checked-in reservation covering the night.  ``open_maintenance``
    counts tickets not yet resolved.  ``pending_housekeeping`` counts
    tasks still in ``pending`` status.  ``revenue_mtd_cents`` sums
    non-voided payments from the first of the month through ``on_date``.
    ``arrears_cents`` sums only positive checked-out balances.
    """
    store = _store_of(service)
    day = _resolve_date(on_date, "on_date")
    day_iso = day.isoformat()
    month_start = day.replace(day=1).isoformat()

    def count(sql, params=()):
        row = _one(store, sql, params)
        return int(row["n"]) if row else 0

    arrivals_list = _rows(
        store,
        "SELECT r.*, g.full_name AS guest_name, rm.number AS room_number "
        "FROM reservations r "
        "JOIN guests g ON g.id = r.guest_id "
        "JOIN rooms rm ON rm.id = r.room_id "
        "WHERE r.check_in = ? AND r.status = 'reserved' ORDER BY r.id",
        (day_iso,),
    )
    departures_list = _rows(
        store,
        "SELECT r.*, g.full_name AS guest_name, rm.number AS room_number "
        "FROM reservations r "
        "JOIN guests g ON g.id = r.guest_id "
        "JOIN rooms rm ON rm.id = r.room_id "
        "WHERE r.check_out = ? AND r.status = 'checked_in' ORDER BY r.id",
        (day_iso,),
    )
    revenue_row = _one(
        store,
        "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM payments "
        "WHERE voided = 0 AND paid_date >= ? AND paid_date <= ?",
        (month_start, day_iso),
    )
    arrears_cents = sum(
        int(row["balance_cents"])
        for row in _balances(store)
        if int(row["balance_cents"]) > 0
    )
    return {
        "date": day_iso,
        "total_rooms": count("SELECT COUNT(*) AS n FROM rooms"),
        "occupied_tonight": count(
            "SELECT COUNT(DISTINCT room_id) AS n FROM reservations "
            "WHERE status IN ('reserved', 'checked_in') "
            "AND check_in <= ? AND check_out > ?",
            (day_iso, day_iso),
        ),
        "arrivals": len(arrivals_list),
        "departures": len(departures_list),
        "dirty_rooms": count(
            "SELECT COUNT(*) AS n FROM rooms WHERE status = 'dirty'"
        ),
        "open_maintenance": count(
            "SELECT COUNT(*) AS n FROM maintenance_tickets "
            "WHERE status != 'resolved'"
        ),
        "pending_housekeeping": count(
            "SELECT COUNT(*) AS n FROM housekeeping_tasks "
            "WHERE status = 'pending'"
        ),
        "revenue_mtd_cents": int(revenue_row["total"]) if revenue_row else 0,
        "arrears_cents": arrears_cents,
        "arrivals_list": arrivals_list,
        "departures_list": departures_list,
    }


# --------------------------------------------------------------------------
# Occupancy / ADR / RevPAR
# --------------------------------------------------------------------------

def occupancy_report(service, start, end):
    """Per-night occupancy with ADR and RevPAR for an inclusive range.

    Rooms sold counts distinct rooms with a reservation in reserved /
    checked_in / checked_out status covering each night, so occupancy
    can never exceed 100% even if imported data overlaps two sold
    stays in one room.  Room revenue for a night is recomputed from
    the current rate rules via ``service.nightly_rate_cents`` (not the
    stored reservation total), counted once per room-night (see
    :func:`_deduped_room_nights` for the preference order).
    ``rooms_total`` is every room in the property, including
    out-of-order rooms, because historical out-of-order periods are
    not recorded.  Basis points and cent averages are rounded half up.
    """
    store = _store_of(service)
    first, last = _validate_range(start, end)
    total_rooms_row = _one(store, "SELECT COUNT(*) AS n FROM rooms")
    rooms_total = int(total_rooms_row["n"]) if total_rooms_row else 0
    reservations = _sold_reservations(store, first, last)
    room_nights = _deduped_room_nights(reservations, first, last)

    days = []
    current = first
    while current <= last:
        night_iso = current.isoformat()
        sold = 0
        revenue = 0
        for (_room_id, night), reservation in room_nights.items():
            if night == night_iso:
                sold += 1
                revenue += _nightly_rate_cents(
                    service, store, reservation["room_type_id"], night_iso
                )
        days.append(
            {
                "date": night_iso,
                "rooms_total": rooms_total,
                "rooms_sold": sold,
                "occupancy_bp": _round_half_up_ratio(sold * 10000, rooms_total),
                "room_revenue_cents": revenue,
            }
        )
        current += timedelta(days=1)

    room_nights_sold = sum(day["rooms_sold"] for day in days)
    room_nights_available = rooms_total * len(days)
    total_revenue = sum(day["room_revenue_cents"] for day in days)
    totals = {
        "room_nights_sold": room_nights_sold,
        "room_nights_available": room_nights_available,
        "occupancy_bp": _round_half_up_ratio(
            room_nights_sold * 10000, room_nights_available
        ),
        "room_revenue_cents": total_revenue,
        "adr_cents": _round_half_up_ratio(total_revenue, room_nights_sold),
        "revpar_cents": _round_half_up_ratio(
            total_revenue, room_nights_available
        ),
    }
    # Totals are exposed both nested and flattened, and the per-day rows
    # under both "days" and "rows", so CLI/web consumers can use either.
    return {
        "start": first.isoformat(),
        "end": last.isoformat(),
        "days": days,
        "rows": days,
        "totals": totals,
        **totals,
    }


def revenue_by_room_type(service, start, end):
    """Room nights and recomputed room revenue grouped by room type.

    Every room type is listed, including types with no sales in the
    range, sorted by revenue descending then name ascending.
    """
    store = _store_of(service)
    first, last = _validate_range(start, end)
    room_types = _rows(
        store, "SELECT id, name FROM room_types ORDER BY name COLLATE NOCASE, id"
    )
    stats = {
        int(rt["id"]): {
            "room_type_id": int(rt["id"]),
            "name": rt["name"],
            "room_nights": 0,
            "revenue_cents": 0,
        }
        for rt in room_types
    }
    # One count per room-night, matching the occupancy report.
    room_nights = _deduped_room_nights(
        _sold_reservations(store, first, last), first, last
    )
    for (_room_id, night_iso), reservation in sorted(room_nights.items()):
        entry = stats.get(int(reservation["room_type_id"]))
        if entry is None:
            continue
        entry["room_nights"] += 1
        entry["revenue_cents"] += _nightly_rate_cents(
            service, store, reservation["room_type_id"], night_iso
        )
    return sorted(
        stats.values(),
        key=lambda item: (-item["revenue_cents"], item["name"].lower(), item["room_type_id"]),
    )


def channel_mix(service, start, end):
    """Reservations and stored room revenue by booking channel.

    Grouped by check-in date inside the inclusive range, excluding
    cancelled and no-show reservations.  Revenue is the stored
    ``total_room_cents`` snapshot, unlike the occupancy report which
    recomputes nightly rates.  Sorted by reservation count descending,
    then channel name.  Channels with no reservations are omitted.
    """
    store = _store_of(service)
    first, last = _validate_range(start, end)
    rows = _rows(
        store,
        "SELECT channel, COUNT(*) AS reservations, "
        "COALESCE(SUM(total_room_cents), 0) AS room_revenue_cents "
        "FROM reservations "
        "WHERE check_in >= ? AND check_in <= ? "
        "AND status NOT IN ('cancelled', 'no_show') "
        "GROUP BY channel "
        "ORDER BY reservations DESC, channel ASC",
        (first.isoformat(), last.isoformat()),
    )
    return [
        {
            "channel": row["channel"],
            "reservations": int(row["reservations"]),
            "room_revenue_cents": int(row["room_revenue_cents"]),
        }
        for row in rows
    ]


# --------------------------------------------------------------------------
# Arrears and housekeeping
# --------------------------------------------------------------------------

def arrears(service):
    """Checked-out reservations with a positive balance, largest first."""
    store = _store_of(service)
    return [
        {
            "reservation_id": int(row["reservation_id"]),
            "guest_name": row["guest_name"],
            "room_number": row["room_number"],
            "check_out": row["check_out"],
            "balance_cents": int(row["balance_cents"]),
        }
        for row in _balances(store)
        if int(row["balance_cents"]) > 0
    ]


def housekeeping_board(service, on_date=None):
    """Every room with its status and pending tasks due by ``on_date``.

    Pending tasks dated on or before ``on_date`` are included so overdue
    work stays visible on today's board.  Rooms are ordered by room
    number; tasks by date then id.
    """
    store = _store_of(service)
    day_iso = _resolve_date(on_date, "on_date").isoformat()
    rooms = _rows(
        store,
        "SELECT id, room_type_id, number, floor, status, notes FROM rooms "
        "ORDER BY number COLLATE NOCASE, id",
    )
    tasks = _rows(
        store,
        "SELECT * FROM housekeeping_tasks "
        "WHERE status = 'pending' AND task_date <= ? "
        "ORDER BY task_date, id",
        (day_iso,),
    )
    tasks_by_room = {}
    for task in tasks:
        tasks_by_room.setdefault(int(task["room_id"]), []).append(task)
    board = []
    for room in rooms:
        pending = tasks_by_room.get(int(room["id"]), [])
        board.append(
            {
                "room_id": int(room["id"]),
                "room_number": room["number"],
                "number": room["number"],
                "room_type_id": int(room["room_type_id"]),
                "floor": int(room["floor"]),
                "status": room["status"],
                "notes": room.get("notes", ""),
                "pending_tasks": pending,
                "pending_task_count": len(pending),
            }
        )
    return board
