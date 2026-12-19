"""Business rules for FleetDesk Pro.

:class:`FleetDeskService` wraps a :class:`~fleetdesk.store.Store` and
holds every rule that spans more than one record:

- vehicle/driver assignments with overlap protection (same vehicle or
  same driver; open-ended assignments count as infinity) and odometer
  monotonicity,
- maintenance recording that advances the linked plan's last-done
  baseline, never backwards,
- fuel recording with odometer monotonicity,
- maintenance due/overdue calculation (distance- and/or time-based),
- driving-licence expiry alerts,
- full-tank-to-full-tank fuel-consumption calculation,
- per-vehicle cost totals, distance, and cost per kilometre,
- dashboard aggregates and idempotent fictional demo seeding.

Conventions (shared with :mod:`fleetdesk.domain`): money is integer
cents, odometer readings are integer kilometres, fuel volume is
integer millilitres, and dates are ISO ``YYYY-MM-DD`` strings.  A
vehicle's odometer never decreases: any record carrying a reading
below the vehicle's current odometer raises
:class:`~fleetdesk.errors.StateError`, and a higher reading advances
the odometer inside the same transaction.

Every mutating operation that touches more than one record runs
inside ``store.transaction()`` and re-checks its preconditions inside
that transaction, so concurrent callers cannot both win.

Only the Python standard library is used.
"""

from __future__ import annotations

from datetime import date as _date
from datetime import timedelta

from .domain import days_between, safe_repr, validate_date
from .errors import ConflictError, StateError, ValidationError

__all__ = [
    "FleetDeskService",
    "MAX_CENTS",
    "MAX_ODOMETER_KM",
    "MAX_VOLUME_ML",
    "DUE_SOON_DAYS",
    "DUE_SOON_KM",
]

#: Upper bound for any single money amount, in cents (see SPEC).
MAX_CENTS = 100_000_000

#: Upper bound for an odometer reading, in kilometres (see SPEC).
MAX_ODOMETER_KM = 10_000_000

#: Upper bound for one fuel fill, in millilitres (1000 litres).
MAX_VOLUME_ML = 1_000_000

#: A plan is "due soon" when due within this many days ...
DUE_SOON_DAYS = 14

#: ... or within this many kilometres.
DUE_SOON_KM = 500

_MAX_NOTES_CHARS = 500
_MAX_KIND_CHARS = 60
_DEMO_NOTE = "Fictional demo data."

#: Sort rank for due-report statuses: most urgent first.
_STATUS_RANK = {"overdue": 0, "due_soon": 1, "ok": 2, "unknown": 3}


# ---------------------------------------------------------------------------
# Small validation helpers (strict types: bool is not an int)
# ---------------------------------------------------------------------------

def _check_id(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(
            f"{field} must be a positive integer, got {safe_repr(value)}"
        )
    return value


def _check_optional_id(value, field: str):
    if value is None:
        return None
    return _check_id(value, field)


def _check_int_range(value, field: str, low: int, high: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < low
        or value > high
    ):
        raise ValidationError(
            f"{field} must be an integer between {low} and {high}, "
            f"got {safe_repr(value)}"
        )
    return value


def _check_odometer(value, field: str = "odometer_km") -> int:
    return _check_int_range(value, field, 0, MAX_ODOMETER_KM)


def _check_cents(value, field: str, *, allow_zero: bool = False) -> int:
    return _check_int_range(value, field, 0 if allow_zero else 1, MAX_CENTS)


def _check_date(value, field: str = "date") -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string, got {safe_repr(value)}"
        )
    return validate_date(value)


def _check_optional_date(value, field: str) -> str:
    """An optional date: empty string means unset, else a real date."""
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string or empty, got {safe_repr(value)}"
        )
    if value == "":
        return ""
    return validate_date(value)


def _check_text(value, field: str, max_chars: int) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {safe_repr(value)}")
    if len(value) > max_chars:
        raise ValidationError(
            f"{field} must be at most {max_chars} characters, "
            f"got {len(value)}"
        )
    return value


def _check_notes(value, field: str = "notes") -> str:
    return _check_text(value, field, _MAX_NOTES_CHARS)


def _check_bool(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be a boolean, got {safe_repr(value)}")
    return value


def _half_up(numerator: int, denominator: int) -> int:
    """``numerator / denominator`` rounded half-up (both positive)."""
    return (2 * numerator + denominator) // (2 * denominator)


def _none_last(value):
    """Sort key fragment: numbers ascending, ``None`` after all numbers."""
    return (1, 0) if value is None else (0, value)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class FleetDeskService:
    """Assignment, maintenance, fuel, cost, and reporting rules."""

    def __init__(self, store) -> None:
        if store is None:
            raise ValidationError("store is required")
        self.store = store

    # -- thin validated wrappers over the store ----------------------------

    def create_vehicle(self, plate, make, model, year, fuel_type="petrol",
                       odometer_km=0, purchase_date="", purchase_cents=0,
                       notes=""):
        """Create a vehicle (field validation lives in domain/store)."""
        _check_int_range(year, "year", 1950, 2100)
        _check_odometer(odometer_km)
        _check_cents(purchase_cents, "purchase_cents", allow_zero=True)
        _check_optional_date(purchase_date, "purchase_date")
        _check_notes(notes)
        return self.store.add_vehicle(
            plate, make, model, year, fuel_type=fuel_type,
            odometer_km=odometer_km, purchase_date=purchase_date,
            purchase_cents=purchase_cents, notes=notes,
        )

    def create_driver(self, name, licence_number="", licence_category="",
                      licence_expiry="", email="", phone="", notes=""):
        """Create a driver (field validation lives in domain/store)."""
        _check_optional_date(licence_expiry, "licence_expiry")
        _check_notes(notes)
        return self.store.add_driver(
            name, licence_number=licence_number,
            licence_category=licence_category,
            licence_expiry=licence_expiry, email=email, phone=phone,
            notes=notes,
        )

    def create_plan(self, vehicle_id, kind, interval_km=None,
                    interval_days=None, last_done_date="",
                    last_done_km=None, notes=""):
        """Create a maintenance plan for an existing vehicle."""
        _check_id(vehicle_id, "vehicle_id")
        _check_text(kind, "kind", _MAX_KIND_CHARS)
        if interval_km is not None:
            _check_int_range(interval_km, "interval_km", 1, 1_000_000)
        if interval_days is not None:
            _check_int_range(interval_days, "interval_days", 1, 3650)
        _check_optional_date(last_done_date, "last_done_date")
        if last_done_km is not None:
            _check_odometer(last_done_km, "last_done_km")
        _check_notes(notes)
        self.store.get_vehicle(vehicle_id)  # NotFoundError if absent
        return self.store.add_plan(
            vehicle_id, kind, interval_km=interval_km,
            interval_days=interval_days, last_done_date=last_done_date,
            last_done_km=last_done_km, notes=notes,
        )

    def record_expense(self, vehicle_id, date, category, amount_cents,
                       vendor="", notes=""):
        """Record a generic vehicle expense for an existing vehicle."""
        _check_id(vehicle_id, "vehicle_id")
        day = _check_date(date)
        _check_cents(amount_cents, "amount_cents")
        _check_notes(notes)
        self.store.get_vehicle(vehicle_id)  # NotFoundError if absent
        return self.store.add_expense(
            vehicle_id, day, category, amount_cents, vendor=vendor,
            notes=notes,
        )

    # -- assignments ---------------------------------------------------------

    @staticmethod
    def _intervals_overlap(start_a, end_a, start_b, end_b) -> bool:
        """Inclusive date-interval overlap; empty end means infinity."""
        if end_b and start_a > end_b:
            return False
        if end_a and start_b > end_a:
            return False
        return True

    def assign(self, vehicle_id, driver_id, start_date, end_date="",
               odometer_start_km=0, notes=""):
        """Assign a driver to a vehicle over a date interval.

        The vehicle must be ``active`` and the driver active.  The
        interval must not overlap any existing assignment of the same
        vehicle or the same driver (open-ended counts as infinity;
        intervals are inclusive, so sharing a single day conflicts).
        A driver whose licence expiry is set must still be licensed
        on the start date and, when an end date is given, on the end
        date too (expiry on the day itself is allowed); an
        open-ended assignment is checked against its start date only,
        so licence alerts remain the tool for watching a licence that
        expires while an open assignment runs.
        ``odometer_start_km`` must not be below the vehicle's current
        odometer and advances it when higher.
        """
        _check_id(vehicle_id, "vehicle_id")
        _check_id(driver_id, "driver_id")
        start = _check_date(start_date, "start_date")
        end = _check_optional_date(end_date, "end_date")
        if end and end < start:
            raise ValidationError(
                f"end_date {end} is before start_date {start}"
            )
        _check_odometer(odometer_start_km, "odometer_start_km")
        _check_notes(notes)
        with self.store.transaction():
            vehicle = self.store.get_vehicle(vehicle_id)
            driver = self.store.get_driver(driver_id)
            if vehicle.status != "active":
                raise StateError(
                    f"vehicle {vehicle.plate} is {vehicle.status}, "
                    "only active vehicles can be assigned"
                )
            if not driver.active:
                raise StateError(
                    f"driver {driver.name} is inactive and cannot "
                    "be assigned"
                )
            if driver.licence_expiry and driver.licence_expiry < start:
                raise StateError(
                    f"driver {driver.name} licence expired "
                    f"{driver.licence_expiry}, before the assignment "
                    f"start date {start}"
                )
            if end and driver.licence_expiry and driver.licence_expiry < end:
                raise StateError(
                    f"driver {driver.name} licence expires "
                    f"{driver.licence_expiry}, before the assignment "
                    f"end date {end}"
                )
            if odometer_start_km < vehicle.odometer_km:
                raise StateError(
                    f"odometer_start_km {odometer_start_km} is below "
                    f"the vehicle odometer {vehicle.odometer_km}"
                )
            for existing in self.store.list_assignments(
                    vehicle_id=vehicle_id):
                if self._intervals_overlap(
                        start, end, existing.start_date,
                        existing.end_date):
                    raise ConflictError(
                        f"vehicle {vehicle.plate} is already assigned "
                        f"from {existing.start_date} to "
                        f"{existing.end_date or 'open-ended'}"
                    )
            for existing in self.store.list_assignments(
                    driver_id=driver_id):
                if self._intervals_overlap(
                        start, end, existing.start_date,
                        existing.end_date):
                    raise ConflictError(
                        f"driver {driver.name} is already assigned "
                        f"from {existing.start_date} to "
                        f"{existing.end_date or 'open-ended'}"
                    )
            assignment = self.store.add_assignment(
                vehicle_id, driver_id, start, end_date=end,
                odometer_start_km=odometer_start_km, notes=notes,
            )
            if odometer_start_km > vehicle.odometer_km:
                self.store.advance_odometer(vehicle_id, odometer_start_km)
            return assignment

    def unassign(self, assignment_id, end_date, odometer_end_km):
        """Close an open assignment and advance the vehicle odometer.

        Only open assignments can be closed.  ``end_date`` must not be
        before the start date; ``odometer_end_km`` must be at least
        the assignment's start reading and at least the vehicle's
        current odometer.
        """
        _check_id(assignment_id, "assignment_id")
        end = _check_date(end_date, "end_date")
        _check_odometer(odometer_end_km, "odometer_end_km")
        with self.store.transaction():
            assignment = self.store.get_assignment(assignment_id)
            if assignment.end_date:
                raise StateError(
                    f"assignment {assignment_id} is already closed "
                    f"(ended {assignment.end_date})"
                )
            if end < assignment.start_date:
                raise ValidationError(
                    f"end_date {end} is before start_date "
                    f"{assignment.start_date}"
                )
            vehicle = self.store.get_vehicle(assignment.vehicle_id)
            if odometer_end_km < assignment.odometer_start_km:
                raise StateError(
                    f"odometer_end_km {odometer_end_km} is below the "
                    f"assignment start reading "
                    f"{assignment.odometer_start_km}"
                )
            if odometer_end_km < vehicle.odometer_km:
                raise StateError(
                    f"odometer_end_km {odometer_end_km} is below the "
                    f"vehicle odometer {vehicle.odometer_km}"
                )
            if odometer_end_km > vehicle.odometer_km:
                self.store.advance_odometer(
                    assignment.vehicle_id, odometer_end_km)
            self.store.close_assignment(
                assignment_id, end, odometer_end_km)
            return self.store.get_assignment(assignment_id)

    # -- maintenance and fuel ------------------------------------------------

    def _check_monotonic(self, vehicle, odometer_km, field="odometer_km"):
        if odometer_km < vehicle.odometer_km:
            raise StateError(
                f"{field} {odometer_km} is below the vehicle "
                f"odometer {vehicle.odometer_km} for {vehicle.plate}"
            )

    def record_maintenance(self, vehicle_id, date, odometer_km, kind,
                           cost_cents, plan_id=None, vendor="",
                           notes=""):
        """Record maintenance, advancing odometer and linked plan.

        When ``plan_id`` is given the plan must belong to the vehicle;
        its ``last_done_date``/``last_done_km`` advance to this record,
        each dimension independently and never backwards.
        """
        _check_id(vehicle_id, "vehicle_id")
        day = _check_date(date)
        _check_odometer(odometer_km)
        _check_text(kind, "kind", _MAX_KIND_CHARS)
        _check_cents(cost_cents, "cost_cents", allow_zero=True)
        _check_optional_id(plan_id, "plan_id")
        _check_notes(notes)
        with self.store.transaction():
            vehicle = self.store.get_vehicle(vehicle_id)
            self._check_monotonic(vehicle, odometer_km)
            plan = None
            if plan_id is not None:
                plan = self.store.get_plan(plan_id)
                if plan.vehicle_id != vehicle_id:
                    raise ValidationError(
                        f"plan {plan_id} belongs to vehicle "
                        f"{plan.vehicle_id}, not vehicle {vehicle_id}"
                    )
            record = self.store.add_maintenance(
                vehicle_id, plan_id, day, odometer_km, kind, cost_cents,
                vendor=vendor, notes=notes,
            )
            if odometer_km > vehicle.odometer_km:
                self.store.advance_odometer(vehicle_id, odometer_km)
            if plan is not None:
                new_date = max(plan.last_done_date, day)
                new_km = odometer_km if plan.last_done_km is None else max(
                    plan.last_done_km, odometer_km)
                if (new_date != plan.last_done_date
                        or new_km != plan.last_done_km):
                    self.store.update_plan_done(plan_id, new_date, new_km)
            return record

    def record_fuel(self, vehicle_id, date, odometer_km, volume_ml,
                    cost_cents, driver_id=None, full_tank=False,
                    notes=""):
        """Record a fuel fill, advancing the vehicle odometer.

        The driver, when given, must exist (activity is not required:
        historical fills may belong to a now-inactive driver).
        """
        _check_id(vehicle_id, "vehicle_id")
        day = _check_date(date)
        _check_odometer(odometer_km)
        _check_int_range(volume_ml, "volume_ml", 1, MAX_VOLUME_ML)
        _check_cents(cost_cents, "cost_cents")
        _check_optional_id(driver_id, "driver_id")
        _check_bool(full_tank, "full_tank")
        _check_notes(notes)
        with self.store.transaction():
            vehicle = self.store.get_vehicle(vehicle_id)
            self._check_monotonic(vehicle, odometer_km)
            if driver_id is not None:
                self.store.get_driver(driver_id)  # NotFoundError
            log = self.store.add_fuel(
                vehicle_id, driver_id, day, odometer_km, volume_ml,
                cost_cents, full_tank=full_tank, notes=notes,
            )
            if odometer_km > vehicle.odometer_km:
                self.store.advance_odometer(vehicle_id, odometer_km)
            return log

    # -- maintenance due calculation -----------------------------------------

    def plan_due(self, plan, vehicle, today) -> dict:
        """Due status of one plan on one vehicle as of ``today``.

        Baselines are the plan's ``last_done_date``/``last_done_km``,
        falling back to the vehicle's ``purchase_date`` and to 0 km
        when unset.  A dimension with no interval, or (for dates) no
        baseline, is unknown and contributes ``None``/``""``.  Status
        is ``overdue`` strictly past a due date/kilometre, ``due_soon``
        within 14 days or 500 km (including exactly due), ``unknown``
        only when neither dimension can be computed, else ``ok``.  A
        computed ``due_date`` may fall after year 2100 (the bound for
        stored dates) when the baseline is late in 2100.
        """
        day = _check_date(today, "today")
        due_date = ""
        days_left = None
        if plan.interval_days is not None:
            baseline = plan.last_done_date or vehicle.purchase_date
            if baseline:
                # Compute directly instead of via domain.add_days:
                # stored dates are bounded to year 2100, but a due
                # date derived from a late-2100 baseline legitimately
                # falls after 2100 and must be reported, not crash
                # the due report/dashboard.  The baseline is already
                # a validated stored date.
                base = _date.fromisoformat(baseline)
                due = base + timedelta(days=plan.interval_days)
                due_date = due.isoformat()
                days_left = (due - _date.fromisoformat(day)).days
        due_km = None
        km_left = None
        if plan.interval_km is not None:
            baseline_km = (
                plan.last_done_km if plan.last_done_km is not None else 0
            )
            due_km = baseline_km + plan.interval_km
            km_left = due_km - vehicle.odometer_km
        if ((days_left is not None and days_left < 0)
                or (km_left is not None and km_left < 0)):
            status = "overdue"
        elif days_left is None and km_left is None:
            status = "unknown"
        elif ((days_left is not None and days_left <= DUE_SOON_DAYS)
                or (km_left is not None and km_left <= DUE_SOON_KM)):
            status = "due_soon"
        else:
            status = "ok"
        return {
            "due_date": due_date,
            "due_km": due_km,
            "status": status,
            "days_left": days_left,
            "km_left": km_left,
        }

    def due_report(self, today) -> list:
        """Every active plan on a non-retired vehicle, most urgent first.

        Rows carry the :meth:`plan_due` fields plus ``plan_id``,
        ``vehicle_id``, ``plate``, and ``kind``.  Sorting is overdue,
        then due_soon, ok, unknown; ties break by ``days_left`` then
        ``km_left`` ascending with ``None`` last, then plate/kind.
        """
        day = _check_date(today, "today")
        vehicles = {v.id: v for v in self.store.list_vehicles()}
        rows = []
        for plan in self.store.list_plans(active_only=True):
            vehicle = vehicles.get(plan.vehicle_id)
            if vehicle is None or vehicle.status == "retired":
                continue
            row = self.plan_due(plan, vehicle, day)
            row.update({
                "plan_id": plan.id,
                "vehicle_id": vehicle.id,
                "plate": vehicle.plate,
                "kind": plan.kind,
            })
            rows.append(row)
        rows.sort(key=lambda r: (
            _STATUS_RANK[r["status"]],
            _none_last(r["days_left"]),
            _none_last(r["km_left"]),
            r["plate"],
            r["kind"],
            r["plan_id"],
        ))
        return rows

    # -- licence alerts --------------------------------------------------------

    def licence_alerts(self, today, within_days=60) -> list:
        """Active drivers whose licence expires within the window.

        Includes already-expired licences (``days_left`` negative).
        Sorted by expiry date, then name.  Rows carry ``driver_id``,
        ``name``, ``licence_number``, ``licence_category``,
        ``licence_expiry``, and ``days_left``.
        """
        day = _check_date(today, "today")
        _check_int_range(within_days, "within_days", 0, 36_500)
        rows = []
        for driver in self.store.list_drivers(active_only=True):
            if not driver.licence_expiry:
                continue
            days_left = days_between(day, driver.licence_expiry)
            if days_left <= within_days:
                rows.append({
                    "driver_id": driver.id,
                    "name": driver.name,
                    "licence_number": driver.licence_number,
                    "licence_category": driver.licence_category,
                    "licence_expiry": driver.licence_expiry,
                    "days_left": days_left,
                })
        rows.sort(key=lambda r: (
            r["licence_expiry"], r["name"], r["driver_id"]))
        return rows

    # -- fuel efficiency and costs ---------------------------------------------

    def fuel_efficiency(self, vehicle_id) -> dict:
        """Full-tank-to-full-tank consumption for one vehicle.

        The measured window runs from the first full tank to the last
        full tank, with fills ordered by odometer reading (then id) --
        not by date, so a backdated fill (recorded late with an
        earlier date but a higher odometer reading) cannot invert the
        window or produce a negative distance.  Volume and cost sum
        the fills after the first full tank up to and including the
        last full tank, over the odometer distance between those
        full tanks (clamped at zero).  ``fills`` is the vehicle's
        total fill count.  ``ml_per_100km`` is rounded half-up and is
        ``None`` when there are fewer than two full tanks or the
        distance is zero.
        """
        _check_id(vehicle_id, "vehicle_id")
        self.store.get_vehicle(vehicle_id)  # NotFoundError if absent
        logs = sorted(
            self.store.list_fuel(vehicle_id=vehicle_id),
            key=lambda log: (log.odometer_km, log.id),
        )
        result = {
            "vehicle_id": vehicle_id,
            "fills": len(logs),
            "distance_km": 0,
            "volume_ml": 0,
            "ml_per_100km": None,
            "cost_cents": 0,
        }
        full_indexes = [i for i, log in enumerate(logs) if log.full_tank]
        if len(full_indexes) < 2:
            return result
        first, last = full_indexes[0], full_indexes[-1]
        window = logs[first + 1:last + 1]
        distance = max(
            0, logs[last].odometer_km - logs[first].odometer_km)
        volume = sum(log.volume_ml for log in window)
        result["distance_km"] = distance
        result["volume_ml"] = volume
        result["cost_cents"] = sum(log.cost_cents for log in window)
        if distance > 0:
            result["ml_per_100km"] = _half_up(volume * 100, distance)
        return result

    def vehicle_costs(self, vehicle_id, start_date="", end_date="") -> dict:
        """Cost totals for one vehicle over an inclusive date range.

        Empty bounds are open.  ``distance_km`` is max-min odometer
        across fuel and maintenance records in range (0 with fewer
        than two readings); ``cents_per_km`` is the total cost over
        that distance, rounded half-up, or ``None`` at distance 0.
        ``expense_by_category`` contains only categories present.
        """
        _check_id(vehicle_id, "vehicle_id")
        start = _check_optional_date(start_date, "start_date")
        end = _check_optional_date(end_date, "end_date")
        if start and end and end < start:
            raise ValidationError(
                f"end_date {end} is before start_date {start}"
            )
        self.store.get_vehicle(vehicle_id)  # NotFoundError if absent

        def in_range(day: str) -> bool:
            return (not start or day >= start) and (not end or day <= end)

        fuel = [log for log in self.store.list_fuel(vehicle_id=vehicle_id)
                if in_range(log.date)]
        maintenance = [
            record for record in
            self.store.list_maintenance(vehicle_id=vehicle_id)
            if in_range(record.date)
        ]
        expenses = [
            expense for expense in
            self.store.list_expenses(vehicle_id=vehicle_id)
            if in_range(expense.date)
        ]
        fuel_cents = sum(log.cost_cents for log in fuel)
        maintenance_cents = sum(r.cost_cents for r in maintenance)
        expenses_cents = sum(e.amount_cents for e in expenses)
        by_category: dict = {}
        for expense in expenses:
            by_category[expense.category] = (
                by_category.get(expense.category, 0) + expense.amount_cents
            )
        readings = [log.odometer_km for log in fuel] + [
            r.odometer_km for r in maintenance]
        distance = (max(readings) - min(readings)) if len(readings) >= 2 else 0
        total = fuel_cents + maintenance_cents + expenses_cents
        return {
            "vehicle_id": vehicle_id,
            "start_date": start,
            "end_date": end,
            "fuel_cents": fuel_cents,
            "maintenance_cents": maintenance_cents,
            "expenses_cents": expenses_cents,
            "total_cents": total,
            "expense_by_category": by_category,
            "distance_km": distance,
            "cents_per_km": (
                _half_up(total, distance) if distance > 0 else None
            ),
        }

    # -- dashboard ---------------------------------------------------------------

    def dashboard(self, today) -> dict:
        """Headline fleet figures as of ``today``.

        ``counts`` is the store's counts dict; money totals cover all
        records of all vehicles, all time.
        """
        day = _check_date(today, "today")
        due = self.due_report(day)
        return {
            "today": day,
            "counts": self.store.counts(),
            "overdue_plans": sum(
                1 for row in due if row["status"] == "overdue"),
            "due_soon_plans": sum(
                1 for row in due if row["status"] == "due_soon"),
            "licence_alerts": len(self.licence_alerts(day)),
            "total_fuel_cents": sum(
                log.cost_cents for log in self.store.list_fuel()),
            "total_maintenance_cents": sum(
                record.cost_cents
                for record in self.store.list_maintenance()),
            "total_expenses_cents": sum(
                expense.amount_cents
                for expense in self.store.list_expenses()),
            "vehicles_in_maintenance": len(
                self.store.list_vehicles(status="maintenance")),
        }

    # -- demo seeding --------------------------------------------------------------

    def seed_demo(self) -> dict:
        """Seed fictional, labelled demo data; idempotent.

        If any vehicle already exists nothing is created and the
        result is ``{"seeded": False, **counts}``.  Otherwise three
        demo vehicles (plates ``DEMO-101``/``DEMO-202``/``DEMO-303``),
        three demo drivers, assignments, maintenance plans (one
        overdue, one due soon, relative to the real current date),
        fuel logs including two full tanks, a maintenance record, and
        expenses are created in one transaction.
        """
        with self.store.transaction():
            if self.store.list_vehicles():
                return {"seeded": False, **self.store.counts()}
            today = _date.today()

            def offset(days: int) -> str:
                return (today + timedelta(days=days)).isoformat()

            van = self.create_vehicle(
                "DEMO-101", "DemoMake", "Cargo Van", 2021,
                fuel_type="diesel", odometer_km=49_500,
                purchase_date=offset(-700), purchase_cents=2_500_000,
                notes=_DEMO_NOTE,
            )
            hatch = self.create_vehicle(
                "DEMO-202", "DemoMake", "City Hatch", 2022,
                fuel_type="petrol", odometer_km=30_000,
                purchase_date=offset(-500), purchase_cents=1_800_000,
                notes=_DEMO_NOTE,
            )
            pickup = self.create_vehicle(
                "DEMO-303", "DemoMake", "Work Pickup", 2020,
                fuel_type="diesel", odometer_km=80_000,
                purchase_date=offset(-900), purchase_cents=2_200_000,
                notes=_DEMO_NOTE,
            )
            driver_one = self.create_driver(
                "Demo Driver One (fictional)",
                licence_number="DEMO-LIC-1", licence_category="B",
                licence_expiry=offset(30), notes=_DEMO_NOTE,
            )
            driver_two = self.create_driver(
                "Demo Driver Two (fictional)",
                licence_number="DEMO-LIC-2", licence_category="B",
                licence_expiry=offset(400), notes=_DEMO_NOTE,
            )
            driver_three = self.create_driver(
                "Demo Driver Three (fictional)",
                licence_number="DEMO-LIC-3", licence_category="C",
                licence_expiry=offset(700), notes=_DEMO_NOTE,
            )
            self.assign(van.id, driver_one.id, offset(-60),
                        odometer_start_km=49_500, notes=_DEMO_NOTE)
            self.assign(hatch.id, driver_two.id, offset(-15),
                        odometer_start_km=30_000, notes=_DEMO_NOTE)
            self.assign(pickup.id, driver_three.id, offset(-45),
                        odometer_start_km=80_000, notes=_DEMO_NOTE)
            # One overdue plan (date-based) on the van ...
            self.create_plan(
                van.id, "Oil change", interval_days=180,
                last_done_date=offset(-200), last_done_km=44_000,
                notes=_DEMO_NOTE,
            )
            # ... one due soon (due in 10 days) on the hatch ...
            self.create_plan(
                hatch.id, "Annual inspection", interval_days=180,
                last_done_date=offset(-170), last_done_km=25_000,
                notes=_DEMO_NOTE,
            )
            # ... and one comfortably ok plan on the pickup.
            self.create_plan(
                pickup.id, "Timing belt", interval_km=15_000,
                interval_days=365, last_done_date=offset(-30),
                last_done_km=80_000, notes=_DEMO_NOTE,
            )
            # Two full tanks on the van with a partial fill between:
            # 40.0 litres over 1000 km in the measured window.
            self.record_fuel(
                van.id, offset(-40), 50_000, 40_000, 6_000,
                driver_id=driver_one.id, full_tank=True, notes=_DEMO_NOTE,
            )
            self.record_fuel(
                van.id, offset(-20), 50_500, 10_000, 1_500,
                driver_id=driver_one.id, notes=_DEMO_NOTE,
            )
            self.record_maintenance(
                van.id, offset(-10), 50_800, "Brake pads", 35_000,
                vendor="Demo Garage (fictional)", notes=_DEMO_NOTE,
            )
            self.record_fuel(
                van.id, offset(-5), 51_000, 30_000, 4_500,
                driver_id=driver_one.id, full_tank=True, notes=_DEMO_NOTE,
            )
            self.record_fuel(
                hatch.id, offset(-7), 30_500, 25_000, 3_750,
                driver_id=driver_two.id, full_tank=True, notes=_DEMO_NOTE,
            )
            self.record_expense(
                van.id, offset(-90), "insurance", 120_000,
                vendor="Demo Insurance (fictional)", notes=_DEMO_NOTE,
            )
            self.record_expense(
                hatch.id, offset(-3), "toll", 1_500, notes=_DEMO_NOTE,
            )
            self.record_expense(
                pickup.id, offset(-12), "tyres", 45_000,
                vendor="Demo Tyres (fictional)", notes=_DEMO_NOTE,
            )
            self.store.set_vehicle_status(pickup.id, "maintenance")
            return {"seeded": True, **self.store.counts()}
