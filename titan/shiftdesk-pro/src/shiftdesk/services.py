"""Scheduling engine for ShiftDesk Pro.

The :class:`Scheduler` wraps a :class:`~shiftdesk.store.Store` and holds
all business rules that span more than one record:

- generating concrete shifts from weekly templates (idempotently),
- deciding whether an employee may take a shift (role, skill,
  availability, approved time off, overlaps, weekly minute cap),
- manual and automatic assignment that never exceeds headcount,
- shift swaps and time-off requests,
- labor-cost reporting with weekly overtime, and coverage reporting.

Conventions (shared with :mod:`shiftdesk.domain`): money is integer
cents, times are minutes since midnight, dates are ISO ``YYYY-MM-DD``
strings, weekdays are Monday=0 .. Sunday=6, and a week starts Monday.

Every mutating operation runs inside ``store.transaction()`` and
re-checks its preconditions inside that transaction, so concurrent
callers cannot double-book a slot or exceed a headcount.  Internal
``_locked`` helpers assume the caller already holds a transaction;
public methods never nest transactions.

Only the Python standard library is used.
"""

from __future__ import annotations

from datetime import date, timedelta

from .domain import (
    MAX_ID,
    Assignment,
    Availability,
    Employee,
    Shift,
    ShiftTemplate,
    SwapRequest,
    TimeOff,
    fmt_minutes,
    overlaps,
    parse_date,
    shift_minutes,
    week_start_of,
)
from .errors import ConflictError, ValidationError

__all__ = ["Scheduler", "seed_demo", "ACTIVE_ASSIGNMENT_STATUSES"]

#: Assignment statuses that occupy a headcount slot and count as work.
ACTIVE_ASSIGNMENT_STATUSES = ("assigned", "confirmed")

#: Shift statuses that auto-assignment may fill.
_FILLABLE_SHIFT_STATUSES = ("open", "published")

_MAX_RANGE_DAYS = 366
_OVERTIME_THRESHOLD_MINUTES = 2_400  # 40 hours per week
_WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


# ---------------------------------------------------------------------------
# Small store-access helper
# ---------------------------------------------------------------------------

def _get(store, kind: str, record_id: int):
    """Fetch one record via ``store.get_<kind>`` (raises NotFoundError)."""
    if (isinstance(record_id, bool) or not isinstance(record_id, int)
            or record_id <= 0 or record_id > MAX_ID):
        raise ValidationError(
            f"{kind} id must be a positive integer no larger than "
            f"{MAX_ID}, got {record_id!r}"
        )
    return getattr(store, f"get_{kind}")(record_id)


def _validate_range(date_from, date_to) -> tuple[date, date]:
    """Parse and bound an inclusive date range (at most 366 days)."""
    start = parse_date(date_from, "date_from")
    end = parse_date(date_to, "date_to")
    if end < start:
        raise ValidationError(f"date_to ({end}) must not be before date_from ({start})")
    if (end - start).days + 1 > _MAX_RANGE_DAYS:
        raise ValidationError(
            f"date range must be at most {_MAX_RANGE_DAYS} days, "
            f"got {(end - start).days + 1}"
        )
    return start, end


class Scheduler:
    """Business rules for shift generation, assignment, swaps and reports."""

    def __init__(self, store) -> None:
        if store is None:
            raise ValidationError("store is required")
        self.store = store
        # Eligibility read cache, active only inside auto_assign (see
        # there); None means "always query the store".
        self._elig_cache: dict | None = None

    # -- internal lookups ---------------------------------------------------

    def _employees(self) -> list[Employee]:
        return sorted(self.store.list_employees(), key=lambda e: e.id or 0)

    def _shifts_in_range(self, start: date, end: date) -> list[Shift]:
        rows = self.store.list_shifts(start.isoformat(), end.isoformat())
        return sorted(rows, key=lambda s: (s.date, s.start_min, s.id or 0))

    def _active_assignments(self, shift_id: int) -> list[Assignment]:
        return [
            a
            for a in self.store.list_assignments(shift_id)
            if a.status in ACTIVE_ASSIGNMENT_STATUSES
        ]

    def _cached(self, key, loader):
        """Read through the auto-assign cache when it is active."""
        cache = self._elig_cache
        if cache is None:
            return loader()
        if key not in cache:
            cache[key] = loader()
        return cache[key]

    def _invalidate_assignment_caches(self) -> None:
        """Drop cache entries an assignment write can change.

        Availability and time-off entries stay: auto-assign never writes
        those, so they remain valid for the whole run.
        """
        cache = self._elig_cache
        if cache is None:
            return
        for key in [k for k in cache
                    if k[0] in ("weekly", "emp_shifts", "shift_assignments")]:
            del cache[key]

    def _weekly_minutes(self, employee_id: int, week_start: str) -> int:
        """Active minutes in a Monday-start week, cancelled shifts excluded."""
        monday = parse_date(week_start)
        # Clamp at the calendar edge instead of overflowing past 9999-12-31.
        sunday = monday + timedelta(
            days=min(6, (date.max - monday).days))

        def load() -> int:
            return sum(
                shift_minutes(shift)
                for shift, _assignment in self.store.employee_shifts(
                    employee_id, monday.isoformat(), sunday.isoformat()
                )
                if shift.status != "cancelled"
            )

        return self._cached(("weekly", employee_id, week_start), load)

    # -- shift generation ---------------------------------------------------

    def generate_shifts(self, date_from, date_to) -> dict:
        """Create concrete shifts from templates for an inclusive range.

        Idempotent: a template/date pair that already has a shift is
        skipped, so re-running the same range creates nothing new.
        Returns ``{"created": int, "skipped_existing": int}``.
        """
        start, end = _validate_range(date_from, date_to)
        created = 0
        skipped = 0
        with self.store.transaction():
            templates = self.store.list_templates()
            day = start
            while day <= end:
                for template in templates:
                    if template.weekday != day.weekday():
                        continue
                    existing = self.store.find_shift_by_template_date(
                        template.id, day.isoformat()
                    )
                    if existing is not None:
                        skipped += 1
                        continue
                    self.store.add_shift(
                        Shift(
                            id=None,
                            date=day.isoformat(),
                            template_id=template.id,
                            role=template.role,
                            start_min=template.start_min,
                            end_min=template.end_min,
                            headcount=template.headcount,
                            required_skill=template.required_skill,
                            status="open",
                        ),
                    )
                    created += 1
                if day >= end:  # avoid overflowing past 9999-12-31
                    break
                day += timedelta(days=1)
        return {"created": created, "skipped_existing": skipped}

    def publish_range(self, date_from, date_to) -> dict:
        """Publish every open shift in an inclusive range, atomically.

        Already-published shifts are skipped and cancelled shifts are
        never resurrected.  The whole range is one transaction.
        Returns ``{"published": int, "skipped_published": int,
        "skipped_cancelled": int, "total": int}``.
        """
        start, end = _validate_range(date_from, date_to)
        published = skipped_published = skipped_cancelled = 0
        with self.store.transaction():
            shifts = self._shifts_in_range(start, end)
            for shift in shifts:
                if shift.status == "cancelled":
                    skipped_cancelled += 1
                elif shift.status == "published":
                    skipped_published += 1
                else:
                    self.store.set_shift_status(shift.id, "published")
                    published += 1
        return {
            "published": published,
            "skipped_published": skipped_published,
            "skipped_cancelled": skipped_cancelled,
            "total": published + skipped_published + skipped_cancelled,
        }

    # -- eligibility --------------------------------------------------------

    def eligibility(self, employee, shift) -> tuple[bool, str]:
        """Return ``(True, "ok")`` or ``(False, reason)`` for an assignment.

        Checks, in order: shift is not cancelled, the employee has not
        declined this shift (a decline is final for auto-assignment and
        swaps; only a manual ``assign(..., force=True)`` may revive it),
        employee is active, role matches the shift,
        required skill is present, an availability window covers the
        whole shift on that weekday, no approved time off covers the
        date, no overlapping active assignment that date, and the
        weekly minute cap (when ``max_weekly_minutes`` > 0) is respected.
        ``employee``/``shift`` may be records or ids.
        """
        if isinstance(employee, int):
            employee = _get(self.store, "employee", employee)
        if isinstance(shift, int):
            shift = _get(self.store, "shift", shift)
        if shift.status == "cancelled":
            return False, f"shift {shift.id} is cancelled"
        if shift.id is not None and employee.id is not None:
            prior_rows = self._cached(
                ("shift_assignments", shift.id),
                lambda: self.store.list_assignments(shift.id),
            )
            if any(a.employee_id == employee.id and a.status == "declined"
                   for a in prior_rows):
                return False, (
                    f"employee {employee.id} declined shift {shift.id}; "
                    "a decline is final unless a manager forces it"
                )
        if not employee.active:
            return False, f"employee {employee.name} is inactive"
        if employee.role != shift.role:
            return False, (
                f"role mismatch: shift needs {shift.role}, "
                f"employee is {employee.role}"
            )
        if shift.required_skill and shift.required_skill not in employee.skills:
            return False, f"missing required skill: {shift.required_skill}"
        shift_day = parse_date(shift.date)
        windows = [
            w
            for w in self._cached(
                ("availability", employee.id),
                lambda: self.store.list_availability(employee.id),
            )
            if w.weekday == shift_day.weekday()
        ]
        if not any(
            w.start_min <= shift.start_min and shift.end_min <= w.end_min
            for w in windows
        ):
            return False, (
                f"not available on {_WEEKDAY_NAMES[shift_day.weekday()]} "
                f"for {fmt_minutes(shift.start_min)}-{fmt_minutes(shift.end_min)}"
            )
        for request in self._cached(
            ("time_off", employee.id),
            lambda: self.store.list_time_off(employee.id),
        ):
            if (
                request.status == "approved"
                and request.start_date <= shift.date <= request.end_date
            ):
                return False, f"approved time off covers {shift.date}"
        for other_shift, assignment in self._cached(
            ("emp_shifts", employee.id, shift.date),
            lambda: self.store.employee_shifts(
                employee.id, shift.date, shift.date),
        ):
            if assignment.status not in ACTIVE_ASSIGNMENT_STATUSES:
                continue
            if other_shift.status == "cancelled":
                continue
            if other_shift.id == shift.id:
                return False, f"already assigned to shift {shift.id}"
            if overlaps(
                shift.start_min, shift.end_min,
                other_shift.start_min, other_shift.end_min,
            ):
                return False, (
                    f"overlapping shift on {shift.date} "
                    f"({fmt_minutes(other_shift.start_min)}-"
                    f"{fmt_minutes(other_shift.end_min)})"
                )
        if employee.max_weekly_minutes > 0:
            week_start = week_start_of(shift.date)
            already = self._weekly_minutes(employee.id, week_start)
            if already + shift_minutes(shift) > employee.max_weekly_minutes:
                return False, (
                    f"weekly cap exceeded: {already} assigned + "
                    f"{shift_minutes(shift)} new > "
                    f"{employee.max_weekly_minutes} max minutes "
                    f"in week of {week_start}"
                )
        return True, "ok"

    # -- assignment ---------------------------------------------------------

    def _assign_locked(
        self, shift: Shift, employee: Employee, *, force: bool = False,
        status: str = "assigned",
    ) -> Assignment:
        """Insert an assignment; caller must hold a transaction."""
        if shift.status == "cancelled":
            raise ConflictError(f"shift {shift.id} is cancelled")
        active = self._active_assignments(shift.id)
        if any(a.employee_id == employee.id for a in active):
            raise ConflictError(
                f"employee {employee.id} is already assigned to shift {shift.id}"
            )
        if len(active) >= shift.headcount:
            raise ConflictError(
                f"shift {shift.id} is full: {len(active)}/{shift.headcount} assigned"
            )
        if not force:
            ok, reason = self.eligibility(employee, shift)
            if not ok:
                raise ConflictError(
                    f"employee {employee.id} cannot take shift {shift.id}: {reason}"
                )
        # A previously declined row for this employee would trip the
        # store's uniqueness rule.  Reaching here with a declined row
        # means force=True (eligibility rejects declined employees), i.e.
        # an explicit manager override, so revive that row instead of
        # inserting a duplicate.
        self._invalidate_assignment_caches()
        for prior in self.store.list_assignments(shift.id):
            if prior.employee_id == employee.id and prior.status == "declined":
                return self.store.set_assignment_status(prior.id, status)
        return self.store.add_assignment(shift.id, employee.id, status)

    def assign(self, shift_id: int, employee_id: int, force: bool = False) -> Assignment:
        """Assign an employee to a shift.

        Headcount, duplicate-assignment and cancelled-shift checks always
        apply; ``force=True`` skips only the eligibility checks (role,
        skill, availability, time off, overlap, weekly cap, and a prior
        decline of this shift) for manual manager overrides.  Without
        ``force``, an employee who declined the shift cannot be
        re-assigned to it.  Raises :class:`ConflictError` with the reason.
        """
        with self.store.transaction():
            shift = _get(self.store, "shift", shift_id)
            employee = _get(self.store, "employee", employee_id)
            return self._assign_locked(shift, employee, force=force)

    def auto_assign(self, date_from, date_to) -> dict:
        """Greedily fill open/published shifts in an inclusive range.

        Shifts are processed by date and start time; shifts starting at
        the same time are ordered scarcest-first (fewest role/skill
        eligible employees) so hard-to-fill shifts get first pick.
        Candidates are scored by fewest minutes already assigned that
        week (fairness), then lower hourly rate, then employee id, so
        the result is deterministic.  Headcount, weekly caps and every
        other eligibility rule are never exceeded.

        Returns ``{"assigned": int, "assignments": [...],
        "unfilled": [{"shift_id", "date", "role", "missing",
        "reasons": {reason: count}}]}``.
        """
        start, end = _validate_range(date_from, date_to)
        assignments: list[dict] = []
        unfilled: list[dict] = []
        # Cache eligibility reads (availability, time off, weekly minutes,
        # per-shift assignments) for this run so the write lock is held
        # for computation, not repeated queries.  Assignment writes
        # invalidate the entries they can change (see _assign_locked).
        previous_cache = self._elig_cache
        self._elig_cache = {}
        try:
            return self._auto_assign_locked(start, end, assignments, unfilled)
        finally:
            self._elig_cache = previous_cache

    def _auto_assign_locked(self, start, end, assignments, unfilled) -> dict:
        with self.store.transaction():
            employees = self._employees()
            shifts = [
                s
                for s in self._shifts_in_range(start, end)
                if s.status in _FILLABLE_SHIFT_STATUSES
            ]

            def scarcity(shift: Shift) -> int:
                return sum(
                    1
                    for e in employees
                    if e.active
                    and e.role == shift.role
                    and (
                        not shift.required_skill
                        or shift.required_skill in e.skills
                    )
                )

            shifts.sort(
                key=lambda s: (s.date, s.start_min, scarcity(s), s.id or 0)
            )
            for shift in shifts:
                reasons: dict[str, int] = {}
                while len(self._active_assignments(shift.id)) < shift.headcount:
                    week_start = week_start_of(shift.date)
                    candidates: list[tuple[int, int, int, Employee]] = []
                    reasons = {}
                    for employee in employees:
                        ok, reason = self.eligibility(employee, shift)
                        if not ok:
                            reasons[reason] = reasons.get(reason, 0) + 1
                            continue
                        weekly = self._weekly_minutes(employee.id, week_start)
                        candidates.append(
                            (weekly, employee.hourly_rate_cents, employee.id, employee)
                        )
                    if not candidates:
                        break
                    candidates.sort(key=lambda item: item[:3])
                    chosen = candidates[0][3]
                    created = self._assign_locked(shift, chosen)
                    assignments.append(
                        {
                            "assignment_id": created.id,
                            "shift_id": shift.id,
                            "employee_id": chosen.id,
                            "date": shift.date,
                        }
                    )
                missing = shift.headcount - len(self._active_assignments(shift.id))
                if missing > 0:
                    unfilled.append(
                        {
                            "shift_id": shift.id,
                            "date": shift.date,
                            "role": shift.role,
                            "missing": missing,
                            "reasons": reasons,
                        }
                    )
        return {
            "assigned": len(assignments),
            "assignments": assignments,
            "unfilled": unfilled,
        }

    def unassign(self, assignment_id: int) -> dict:
        """Delete an assignment, freeing its headcount slot."""
        with self.store.transaction():
            assignment = _get(self.store, "assignment", assignment_id)
            self.store.delete_assignment(assignment.id)
        return {"deleted": True, "assignment_id": assignment_id}

    def _set_assignment_status(self, assignment_id: int, target: str) -> Assignment:
        with self.store.transaction():
            assignment = _get(self.store, "assignment", assignment_id)
            if assignment.status == target:
                return assignment
            if assignment.status == "declined":
                raise ConflictError(
                    f"assignment {assignment_id} was declined and cannot "
                    f"become {target}"
                )
            self.store.set_assignment_status(assignment.id, target)
            return _get(self.store, "assignment", assignment.id)

    def confirm_assignment(self, assignment_id: int) -> Assignment:
        """Mark an assignment confirmed (idempotent)."""
        return self._set_assignment_status(assignment_id, "confirmed")

    def decline_assignment(self, assignment_id: int) -> Assignment:
        """Mark an assignment declined, freeing its headcount slot."""
        return self._set_assignment_status(assignment_id, "declined")

    # -- swaps --------------------------------------------------------------

    def request_swap(
        self, assignment_id: int, to_employee_id: int | None = None
    ) -> SwapRequest:
        """Request handing an assignment to another (or any) employee.

        Only assigned/confirmed assignments can be swapped, and an
        assignment may have at most one pending swap at a time.  Target
        eligibility is revalidated when the swap is approved.
        """
        with self.store.transaction():
            assignment = _get(self.store, "assignment", assignment_id)
            if assignment.status not in ACTIVE_ASSIGNMENT_STATUSES:
                raise ConflictError(
                    f"assignment {assignment_id} is {assignment.status}; "
                    "only assigned/confirmed assignments can be swapped"
                )
            shift = _get(self.store, "shift", assignment.shift_id)
            if shift.status == "cancelled":
                raise ConflictError(
                    f"shift {shift.id} is cancelled; its assignments "
                    "cannot be swapped"
                )
            if to_employee_id is not None:
                _get(self.store, "employee", to_employee_id)
                if to_employee_id == assignment.employee_id:
                    raise ValidationError(
                        "to_employee_id must differ from the assigned employee"
                    )
            for swap in self.store.list_swaps(status="pending"):
                if swap.assignment_id == assignment_id:
                    raise ConflictError(
                        f"assignment {assignment_id} already has pending "
                        f"swap {swap.id}"
                    )
            return self.store.add_swap(
                SwapRequest(
                    id=None,
                    assignment_id=assignment_id,
                    from_employee_id=assignment.employee_id,
                    to_employee_id=to_employee_id,
                    status="pending",
                ),
            )

    def approve_swap(self, swap_id: int) -> Assignment:
        """Approve a pending swap and move the assignment atomically.

        The target's eligibility is revalidated at approval time.  For
        an open swap (no target) the best eligible employee is picked
        with the same fairness scoring as :meth:`auto_assign`; if nobody
        is eligible a :class:`ConflictError` is raised and the swap
        stays pending.  Returns the new assignment.  The old assignment
        is marked declined (not deleted, so the swap record keeps its
        audit trail) in the same transaction, keeping the active
        headcount unchanged.
        """
        with self.store.transaction():
            swap = _get(self.store, "swap", swap_id)
            if swap.status != "pending":
                raise ConflictError(f"swap {swap_id} is {swap.status}, not pending")
            assignment = _get(self.store, "assignment", swap.assignment_id)
            if assignment.status not in ACTIVE_ASSIGNMENT_STATUSES:
                raise ConflictError(
                    f"assignment {assignment.id} is {assignment.status}; "
                    "it can no longer be swapped"
                )
            shift = _get(self.store, "shift", assignment.shift_id)
            if shift.status == "cancelled":
                raise ConflictError(
                    f"shift {shift.id} is cancelled; swap {swap_id} "
                    "cannot be approved"
                )
            if swap.to_employee_id is not None:
                target = _get(self.store, "employee", swap.to_employee_id)
                ok, reason = self.eligibility(target, shift)
                if not ok:
                    raise ConflictError(
                        f"swap target {target.id} cannot take shift "
                        f"{shift.id}: {reason}"
                    )
            else:
                week_start = week_start_of(shift.date)
                candidates = []
                for employee in self._employees():
                    if employee.id == assignment.employee_id:
                        continue
                    ok, _reason = self.eligibility(employee, shift)
                    if ok:
                        weekly = self._weekly_minutes(employee.id, week_start)
                        candidates.append(
                            (weekly, employee.hourly_rate_cents, employee.id, employee)
                        )
                if not candidates:
                    raise ConflictError(
                        f"no eligible employee can take shift {shift.id} "
                        f"for swap {swap_id}"
                    )
                candidates.sort(key=lambda item: item[:3])
                target = candidates[0][3]
            self.store.set_assignment_status(assignment.id, "declined")
            created = None
            for prior in self.store.list_assignments(shift.id):
                if prior.employee_id == target.id and prior.status == "declined":
                    created = self.store.set_assignment_status(
                        prior.id, assignment.status
                    )
                    break
            if created is None:
                created = self.store.add_assignment(
                    shift.id, target.id, assignment.status
                )
            self.store.set_swap_status(swap.id, "approved")
            return created

    def _close_swap(self, swap_id: int, target_status: str) -> SwapRequest:
        with self.store.transaction():
            swap = _get(self.store, "swap", swap_id)
            if swap.status == target_status:
                return swap
            if swap.status != "pending":
                raise ConflictError(
                    f"swap {swap_id} is {swap.status}; only pending swaps "
                    f"can become {target_status}"
                )
            self.store.set_swap_status(swap.id, target_status)
            return _get(self.store, "swap", swap.id)

    def reject_swap(self, swap_id: int) -> SwapRequest:
        """Reject a pending swap; the assignment is unchanged."""
        return self._close_swap(swap_id, "rejected")

    def cancel_swap(self, swap_id: int) -> SwapRequest:
        """Cancel a pending swap; the assignment is unchanged."""
        return self._close_swap(swap_id, "cancelled")

    # -- time off -----------------------------------------------------------

    def request_time_off(
        self, employee_id: int, start_date, end_date, reason: str = ""
    ) -> TimeOff:
        """Create a pending time-off request for an employee."""
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date")
        if end < start:
            raise ValidationError(
                f"end_date ({end}) must not be before start_date ({start})"
            )
        with self.store.transaction():
            _get(self.store, "employee", employee_id)
            return self.store.add_time_off(
                TimeOff(
                    id=None,
                    employee_id=employee_id,
                    start_date=start.isoformat(),
                    end_date=end.isoformat(),
                    reason=reason or "",
                    status="pending",
                ),
            )

    def approve_time_off(self, time_off_id: int) -> dict:
        """Approve a time-off request and report assignment conflicts.

        Approval always succeeds for a pending request (managers may
        reassign later); assignments the employee already holds inside
        the approved window are reported so they can be swapped or
        unassigned.  Returns ``{"time_off": TimeOff,
        "conflicting_assignments": [assignment_id, ...]}``.
        """
        with self.store.transaction():
            request = _get(self.store, "time_off", time_off_id)
            if request.status != "pending":
                raise ConflictError(
                    f"time off {time_off_id} is {request.status}, not pending"
                )
            self.store.set_time_off_status(request.id, "approved")
            conflicts = [
                assignment.id
                for shift, assignment in self.store.employee_shifts(
                    request.employee_id, request.start_date, request.end_date
                )
                if assignment.status in ACTIVE_ASSIGNMENT_STATUSES
                and shift.status != "cancelled"
            ]
            return {
                "time_off": _get(self.store, "time_off", request.id),
                "conflicting_assignments": sorted(conflicts),
            }

    def reject_time_off(self, time_off_id: int) -> TimeOff:
        """Reject a pending time-off request."""
        with self.store.transaction():
            request = _get(self.store, "time_off", time_off_id)
            if request.status != "pending":
                raise ConflictError(
                    f"time off {time_off_id} is {request.status}, not pending"
                )
            self.store.set_time_off_status(request.id, "rejected")
            return _get(self.store, "time_off", request.id)

    # -- reports ------------------------------------------------------------

    def labor_cost(self, date_from, date_to) -> dict:
        """Labor cost per employee for an inclusive range.

        Only assigned/confirmed assignments on non-cancelled shifts
        count.  Overtime is computed per Monday-start week: minutes
        beyond 2400 (40h) in a week are paid at 1.5x the hourly rate.
        Weeks are clipped to the requested range, so a partial week at
        a range edge only counts the minutes inside the range.

        Cost math is integer cents.  For one employee-week::

            cost = round_half_up(
                (2 * regular_minutes + 3 * overtime_minutes)
                * hourly_rate_cents / 120
            )

        (the 3/2 overtime factor folded into the numerator), rounded
        half-up once per employee-week, then summed.  Returns
        ``{"date_from", "date_to", "employees": {id: {...}},
        "totals": {...}}``.
        """
        start, end = _validate_range(date_from, date_to)
        employees = {e.id: e for e in self._employees()}
        # employee_id -> week_start -> minutes
        weekly: dict[int, dict[str, int]] = {}
        for shift in self._shifts_in_range(start, end):
            if shift.status == "cancelled":
                continue
            week = week_start_of(shift.date)
            for assignment in self._active_assignments(shift.id):
                per_week = weekly.setdefault(assignment.employee_id, {})
                per_week[week] = per_week.get(week, 0) + shift_minutes(shift)

        per_employee: dict[int, dict] = {}
        totals = {
            "minutes": 0,
            "regular_minutes": 0,
            "overtime_minutes": 0,
            "cost_cents": 0,
        }
        for employee_id in sorted(weekly):
            employee = employees.get(employee_id)
            rate = employee.hourly_rate_cents if employee else 0
            minutes = regular = overtime = cost = 0
            for week_minutes in weekly[employee_id].values():
                week_regular = min(week_minutes, _OVERTIME_THRESHOLD_MINUTES)
                week_overtime = week_minutes - week_regular
                numerator = (2 * week_regular + 3 * week_overtime) * rate
                # Round half up: add half the denominator before flooring.
                cost += (numerator + 60) // 120
                minutes += week_minutes
                regular += week_regular
                overtime += week_overtime
            per_employee[employee_id] = {
                "employee_id": employee_id,
                "name": employee.name if employee else "",
                "hourly_rate_cents": rate,
                "minutes": minutes,
                "regular_minutes": regular,
                "overtime_minutes": overtime,
                "cost_cents": cost,
            }
            totals["minutes"] += minutes
            totals["regular_minutes"] += regular
            totals["overtime_minutes"] += overtime
            totals["cost_cents"] += cost
        return {
            "date_from": start.isoformat(),
            "date_to": end.isoformat(),
            "employees": per_employee,
            "totals": totals,
        }

    def coverage(self, date_from, date_to) -> dict:
        """Per-shift coverage plus summary counts for an inclusive range.

        Returns ``{"shifts": [{shift_id, date, role, needed, assigned,
        missing, status}, ...], "summary": {...}}``.  Summary headcount
        figures exclude cancelled shifts (counted separately).
        """
        start, end = _validate_range(date_from, date_to)
        rows = []
        summary = {
            "shifts": 0,
            "cancelled_shifts": 0,
            "needed": 0,
            "assigned": 0,
            "missing": 0,
            "fully_covered": 0,
        }
        for shift in self._shifts_in_range(start, end):
            assigned = len(self._active_assignments(shift.id))
            missing = max(0, shift.headcount - assigned)
            rows.append(
                {
                    "shift_id": shift.id,
                    "date": shift.date,
                    "role": shift.role,
                    "needed": shift.headcount,
                    "assigned": assigned,
                    "missing": missing,
                    "status": shift.status,
                }
            )
            if shift.status == "cancelled":
                summary["cancelled_shifts"] += 1
                continue
            summary["shifts"] += 1
            summary["needed"] += shift.headcount
            summary["assigned"] += assigned
            summary["missing"] += missing
            if missing == 0:
                summary["fully_covered"] += 1
        return {"shifts": rows, "summary": summary}

    def employee_hours(self, employee_id: int, date_from, date_to) -> dict:
        """Active shifts and total minutes for one employee in a range."""
        start, end = _validate_range(date_from, date_to)
        employee = _get(self.store, "employee", employee_id)
        rows = []
        total = 0
        pairs = self.store.employee_shifts(
            employee_id, start.isoformat(), end.isoformat()
        )
        for shift, assignment in sorted(
            pairs, key=lambda pair: (pair[0].date, pair[0].start_min, pair[0].id or 0)
        ):
            if assignment.status not in ACTIVE_ASSIGNMENT_STATUSES:
                continue
            if shift.status == "cancelled":
                continue
            minutes = shift_minutes(shift)
            total += minutes
            rows.append(
                {
                    "assignment_id": assignment.id,
                    "shift_id": shift.id,
                    "date": shift.date,
                    "role": shift.role,
                    "start_min": shift.start_min,
                    "end_min": shift.end_min,
                    "minutes": minutes,
                    "status": assignment.status,
                }
            )
        return {
            "employee_id": employee.id,
            "name": employee.name,
            "date_from": start.isoformat(),
            "date_to": end.isoformat(),
            "minutes": total,
            "shift_count": len(rows),
            "shifts": rows,
        }


# ---------------------------------------------------------------------------
# Demo seed data (fictional, clearly labelled)
# ---------------------------------------------------------------------------

def seed_demo(store) -> dict:
    """Seed fictional demo data so a fresh install is explorable.

    Creates 8 employees (names prefixed ``"Demo "``), their weekly
    availability and 6 shift templates, generates two weeks of shifts
    starting next Monday, auto-assigns them, and leaves one pending
    swap and one pending time-off request to play with.  All people and
    figures are invented for demonstration only.

    Idempotent-ish: if any employees already exist nothing is created
    and ``{"seeded": False, ...}`` is returned.
    """
    scheduler = Scheduler(store)

    # (name, role, skills, rate_cents, max_weekly_minutes, weekdays, window)
    roster = [
        ("Demo Maya Levi", "cashier", ("pos", "returns"), 4200, 2400,
         (0, 1, 2, 3, 4), (8 * 60, 17 * 60)),
        ("Demo Noam Cohen", "cashier", ("pos",), 4000, 2400,
         (0, 1, 2, 3, 4, 5), (8 * 60, 17 * 60)),
        ("Demo Yael Bar", "cashier", ("pos", "returns"), 4300, 1800,
         (1, 3, 5, 6), (12 * 60, 21 * 60)),
        ("Demo Omar Haddad", "cook", ("grill", "prep"), 5500, 2400,
         (0, 1, 2, 3, 4), (9 * 60, 18 * 60)),
        ("Demo Lior Shani", "cook", ("prep",), 5000, 2400,
         (0, 1, 2, 4, 5), (9 * 60, 18 * 60)),
        ("Demo Sara Klein", "driver", ("license-b", "city"), 4800, 2400,
         (0, 1, 2, 3, 4), (7 * 60, 16 * 60)),
        ("Demo Adam Peretz", "driver", ("license-b",), 4600, 2400,
         (1, 2, 3, 4, 5), (7 * 60, 16 * 60)),
        ("Demo Rina Azulay", "manager", ("pos", "grill", "license-b"), 8000, 2400,
         (0, 1, 2, 3, 4), (8 * 60, 18 * 60)),
    ]
    templates = [
        # (name, role, weekday, start, end, headcount, required_skill)
        ("Morning register", "cashier", 0, 9 * 60, 13 * 60, 2, "pos"),
        ("Midweek register", "cashier", 2, 9 * 60, 13 * 60, 2, "pos"),
        ("Weekend register", "cashier", 5, 13 * 60, 17 * 60, 1, "pos"),
        ("Lunch kitchen", "cook", 1, 10 * 60, 15 * 60, 2, "prep"),
        ("Friday kitchen", "cook", 4, 10 * 60, 15 * 60, 1, "grill"),
        ("Morning deliveries", "driver", 3, 8 * 60, 12 * 60, 1, "license-b"),
    ]

    employees: list[Employee] = []
    with store.transaction():
        # Existence check inside the write transaction, so two concurrent
        # seeds cannot both pass the check and duplicate the roster.
        if scheduler._employees():
            return {"seeded": False, "reason": "employees already exist"}
        for name, role, skills, rate, cap, weekdays, window in roster:
            employee = store.add_employee(
                Employee(
                    id=None,
                    name=name,
                    role=role,
                    skills=skills,
                    hourly_rate_cents=rate,
                    max_weekly_minutes=cap,
                    active=True,
                ),
            )
            employees.append(employee)
            store.set_availability(
                employee.id,
                [
                    Availability(
                        employee_id=employee.id,
                        weekday=weekday,
                        start_min=window[0],
                        end_min=window[1],
                    )
                    for weekday in weekdays
                ],
            )
        for name, role, weekday, start_min, end_min, headcount, skill in templates:
            store.add_template(
                ShiftTemplate(
                    id=None,
                    name=name,
                    role=role,
                    weekday=weekday,
                    start_min=start_min,
                    end_min=end_min,
                    headcount=headcount,
                    required_skill=skill,
                ),
            )

    today = date.today()
    next_monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    range_end = next_monday + timedelta(days=13)  # two full weeks
    generated = scheduler.generate_shifts(next_monday, range_end)
    assigned = scheduler.auto_assign(next_monday, range_end)

    swap_id = None
    if assigned["assignments"]:
        first = assigned["assignments"][0]
        try:
            swap = scheduler.request_swap(first["assignment_id"])
            swap_id = swap.id
        except ConflictError:
            swap_id = None
    time_off = scheduler.request_time_off(
        employees[0].id,
        range_end + timedelta(days=7),
        range_end + timedelta(days=9),
        "Demo vacation (fictional)",
    )
    return {
        "seeded": True,
        "employees": len(employees),
        "templates": len(templates),
        "date_from": next_monday.isoformat(),
        "date_to": range_end.isoformat(),
        "shifts_created": generated["created"],
        "assignments": assigned["assigned"],
        "unfilled_shifts": len(assigned["unfilled"]),
        "pending_swap_id": swap_id,
        "pending_time_off_id": time_off.id,
    }
