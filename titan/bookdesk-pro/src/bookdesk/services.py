"""Business rules for BookDesk Pro.

:class:`BookDeskService` wraps a :class:`~bookdesk.store.Store` and holds
every rule that spans more than one record:

- slot search and conflict-safe booking (working hours, date blocks,
  buffer-aware overlaps in both directions, customer double-booking),
- cancellation with FIFO waitlist promotion (backfill),
- completion / no-show handling with an integer-cents ledger,
- rescheduling that leaves the original booking untouched on failure,
- balances, dashboard figures, utilization, and reminders,
- idempotent fictional demo seeding.

Conventions (shared with :mod:`bookdesk.domain`): money is integer
cents, times are minutes since midnight, dates are ISO ``YYYY-MM-DD``
strings, and weekdays are Monday=0 .. Sunday=6.

Occupancy model: a booking occupies ``[start, end + buffer)`` on its
resource, where the buffer belongs to the booked service.  A candidate
booking must fit its own duration *and* buffer inside the resource's
working hours, must not overlap a date block with its occupied
interval, and must not overlap another occupying booking's occupied
interval.  Intervals are half-open, so back-to-back bookings (one
ending exactly where the next one's occupancy begins) are allowed.

Every mutating operation runs inside ``store.transaction()`` and
re-checks its preconditions inside that transaction, so concurrent
callers cannot both win the same slot.  Internal ``_locked`` helpers
assume the caller already holds a transaction; public methods never
rely on nesting beyond the store's own depth counter.

Only the Python standard library is used.
"""

from __future__ import annotations

from datetime import date as _date
from datetime import timedelta

from .domain import (
    Slot,
    overlaps,
    validate_date,
    validate_minutes,
    weekday_of,
)
from .errors import ConflictError, StateError, ValidationError

__all__ = ["BookDeskService", "OCCUPYING_STATUSES", "MAX_CENTS"]

#: Booking statuses that occupy a resource (and count as booked time).
OCCUPYING_STATUSES = ("confirmed", "completed")

#: Upper bound for any single money amount, in cents (see SPEC).
MAX_CENTS = 100_000_000

_MAX_RANGE_DAYS = 366
_MIN_STEP_MINUTES = 5
_MAX_STEP_MINUTES = 120
_MAX_NOTES_CHARS = 500
_DEMO_MARKER = "(fictional)"


# ---------------------------------------------------------------------------
# Small validation helpers (strict types: bool is not an int)
# ---------------------------------------------------------------------------

def _check_id(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(
            f"{field} must be a positive integer, got {value!r}"
        )
    return value


def _check_cents(value, field: str, *, allow_zero: bool = False) -> int:
    low = 0 if allow_zero else 1
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < low
        or value > MAX_CENTS
    ):
        raise ValidationError(
            f"{field} must be an integer between {low} and {MAX_CENTS} "
            f"cents, got {value!r}"
        )
    return value


def _check_minutes(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be an integer number of minutes, got {value!r}"
        )
    return validate_minutes(value, field)


def _check_start_minute(value, field: str = "start_minute") -> int:
    """A start minute: 0..1439 (1440 is only meaningful as an end)."""
    minute = _check_minutes(value, field)
    if minute >= 1440:
        raise ValidationError(
            f"{field} must be before 24:00, got {value!r}"
        )
    return minute


def _check_date(value, field: str = "date") -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string, got {value!r}"
        )
    return validate_date(value)


def _check_notes(value, field: str = "notes") -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {value!r}")
    if len(value) > _MAX_NOTES_CHARS:
        raise ValidationError(
            f"{field} must be at most {_MAX_NOTES_CHARS} characters, "
            f"got {len(value)}"
        )
    return value


def _parse_iso(value: str) -> _date:
    """Parse an already-validated ISO date string."""
    return _date.fromisoformat(value)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class BookDeskService:
    """Conflict-safe booking, waitlist, ledger, and reporting rules."""

    def __init__(self, store) -> None:
        if store is None:
            raise ValidationError("store is required")
        self.store = store

    # -- thin validated wrappers over the store ----------------------------

    def create_customer(self, name, email="", phone="", notes=""):
        """Create a customer (validation lives in domain/store)."""
        return self.store.add_customer(
            name, email=email, phone=phone, notes=notes
        )

    def create_service(self, name, duration_minutes, price_cents,
                       buffer_minutes=0, deposit_cents=0):
        """Create a bookable service."""
        return self.store.add_service(
            name,
            duration_minutes,
            price_cents,
            buffer_minutes=buffer_minutes,
            deposit_cents=deposit_cents,
        )

    def create_resource(self, name, kind="staff"):
        """Create a bookable resource (staff, room, or equipment)."""
        return self.store.add_resource(name, kind=kind)

    def set_hours(self, resource_id, weekday, start_minute, end_minute):
        """Set (replacing) one weekday's working hours for a resource."""
        _check_id(resource_id, "resource_id")
        if (
            isinstance(weekday, bool)
            or not isinstance(weekday, int)
            or not 0 <= weekday <= 6
        ):
            raise ValidationError(
                f"weekday must be an integer 0..6, got {weekday!r}"
            )
        start = _check_minutes(start_minute, "start_minute")
        end = _check_minutes(end_minute, "end_minute")
        if start >= end:
            raise ValidationError(
                "working hours start must be before end, "
                f"got {start}..{end}"
            )
        self.store.get_resource(resource_id)  # clean NotFoundError
        return self.store.set_working_hours(
            resource_id, weekday, start, end
        )

    def add_block(self, resource_id, date, start_minute, end_minute,
                  reason=""):
        """Block a resource for part (or all) of a date."""
        _check_id(resource_id, "resource_id")
        day = _check_date(date)
        start = _check_minutes(start_minute, "start_minute")
        end = _check_minutes(end_minute, "end_minute")
        if start >= end:
            raise ValidationError(
                f"block start must be before end, got {start}..{end}"
            )
        _check_notes(reason, "reason")
        self.store.get_resource(resource_id)  # clean NotFoundError
        return self.store.add_block(
            resource_id, day, start, end, reason=reason
        )

    # -- internal feasibility machinery ------------------------------------

    def _service_buffer(self, service_id: int, cache: dict) -> int:
        if service_id not in cache:
            cache[service_id] = self.store.get_service(
                service_id
            ).buffer_minutes
        return cache[service_id]

    def _occupying_bookings(self, resource_id, day, exclude_booking_id=None):
        """Confirmed/completed bookings on one resource and date."""
        rows = self.store.list_bookings(
            date=day, resource_id=resource_id
        )
        return [
            b for b in rows
            if b.status in OCCUPYING_STATUSES
            and b.id != exclude_booking_id
        ]

    def _feasibility_error(self, service, resource, day, start_minute,
                           *, exclude_booking_id=None,
                           buffer_cache=None):
        """Return a message if the candidate cannot be booked, else None.

        Checks, in order: working-hours containment of duration plus
        buffer, overlap with date blocks (occupied interval), and
        buffer-aware overlap with occupying bookings in both
        directions (the candidate's buffer after it and each existing
        booking's buffer after it).
        """
        if buffer_cache is None:
            buffer_cache = {}
        end_minute = start_minute + service.duration_minutes
        occupied_end = min(end_minute + service.buffer_minutes, 1440)

        hours = self.store.working_hours_for(
            resource.id, weekday_of(day)
        )
        if hours is None:
            return (
                f"resource {resource.id} does not work on {day}"
            )
        if start_minute < hours.start_minute:
            return "booking starts before working hours"
        if end_minute + service.buffer_minutes > hours.end_minute:
            return (
                "booking plus its buffer ends after working hours"
            )

        for block in self.store.list_blocks(
            resource_id=resource.id, date=day
        ):
            if overlaps(
                start_minute, occupied_end,
                block.start_minute, block.end_minute,
            ):
                return "booking overlaps a blocked period"

        for other in self._occupying_bookings(
            resource.id, day, exclude_booking_id
        ):
            other_buffer = self._service_buffer(
                other.service_id, buffer_cache
            )
            other_occupied_end = other.occupied_end(other_buffer)
            if overlaps(
                start_minute, occupied_end,
                other.start_minute, other_occupied_end,
            ):
                return (
                    f"booking overlaps booking {other.id} "
                    "(including buffer time)"
                )
        return None

    def _customer_conflict(self, customer_id, day, start_minute,
                           end_minute, *, exclude_booking_id=None):
        """True if the customer already holds an overlapping confirmed
        booking that date (actual booking intervals, half-open)."""
        rows = self.store.list_bookings(
            date=day, customer_id=customer_id, status="confirmed"
        )
        for other in rows:
            if other.id == exclude_booking_id:
                continue
            if overlaps(
                start_minute, end_minute,
                other.start_minute, other.end_minute,
            ):
                return other
        return None

    def _active_service(self, service_id):
        _check_id(service_id, "service_id")
        service = self.store.get_service(service_id)
        if not service.active:
            raise StateError(f"service {service_id} is inactive")
        return service

    def _active_resource(self, resource_id):
        _check_id(resource_id, "resource_id")
        resource = self.store.get_resource(resource_id)
        if not resource.active:
            raise StateError(f"resource {resource_id} is inactive")
        return resource

    # -- slot search --------------------------------------------------------

    def find_slots(self, service_id, date, resource_id=None,
                   step_minutes=15):
        """Feasible start times for a service on a date.

        Starts lie on a ``step_minutes`` grid anchored at each
        resource's opening time.  A start is feasible when duration
        plus buffer fits inside working hours, the occupied interval
        avoids blocks, and it avoids every occupying booking's
        occupied interval.  Without ``resource_id`` only active
        resources are considered; naming an inactive resource (or an
        inactive service) raises :class:`StateError`.  Sorted by
        start, then resource_id.
        """
        day = _check_date(date)
        if (
            isinstance(step_minutes, bool)
            or not isinstance(step_minutes, int)
            or not _MIN_STEP_MINUTES <= step_minutes <= _MAX_STEP_MINUTES
        ):
            raise ValidationError(
                f"step_minutes must be an integer "
                f"{_MIN_STEP_MINUTES}..{_MAX_STEP_MINUTES}, "
                f"got {step_minutes!r}"
            )
        service = self._active_service(service_id)
        if resource_id is not None:
            resources = [self._active_resource(resource_id)]
        else:
            resources = [
                r for r in self.store.list_resources() if r.active
            ]

        buffer_cache: dict = {}
        slots: list[Slot] = []
        for resource in resources:
            hours = self.store.working_hours_for(
                resource.id, weekday_of(day)
            )
            if hours is None:
                continue
            latest_start = (
                hours.end_minute
                - service.duration_minutes
                - service.buffer_minutes
            )
            start = hours.start_minute
            while start <= latest_start:
                if self._feasibility_error(
                    service, resource, day, start,
                    buffer_cache=buffer_cache,
                ) is None:
                    slots.append(Slot(
                        resource_id=resource.id,
                        date=day,
                        start_minute=start,
                        end_minute=start + service.duration_minutes,
                    ))
                start += step_minutes
        slots.sort(key=lambda s: (s.start_minute, s.resource_id))
        return slots

    # -- booking lifecycle --------------------------------------------------

    def book(self, customer_id, service_id, resource_id, date,
             start_minute, notes=""):
        """Book a service, revalidating every feasibility rule.

        The exact start need not lie on any step grid.  Price and
        deposit are snapshotted from the service.  The whole check and
        insert run in one store transaction so concurrent bookings
        cannot both win.  Raises :class:`ConflictError` for any
        feasibility failure, including the same customer already
        holding an overlapping confirmed booking that date.
        """
        _check_id(customer_id, "customer_id")
        day = _check_date(date)
        start = _check_start_minute(start_minute)
        _check_notes(notes)
        with self.store.transaction():
            return self._book_locked(
                customer_id, service_id, resource_id, day, start,
                notes=notes,
            )

    def _book_locked(self, customer_id, service_id, resource_id, day,
                     start, notes=""):
        """``book`` body; caller must hold a store transaction."""
        self.store.get_customer(customer_id)  # NotFoundError if absent
        service = self._active_service(service_id)
        resource = self._active_resource(resource_id)
        end = start + service.duration_minutes
        problem = self._feasibility_error(service, resource, day, start)
        if problem is not None:
            raise ConflictError(problem)
        clash = self._customer_conflict(customer_id, day, start, end)
        if clash is not None:
            raise ConflictError(
                f"customer {customer_id} already holds overlapping "
                f"confirmed booking {clash.id} on {day}"
            )
        return self.store.add_booking(
            customer_id,
            service_id,
            resource_id,
            day,
            start,
            end,
            service.price_cents,
            service.deposit_cents,
            notes=notes,
        )

    def cancel(self, booking_id):
        """Cancel a confirmed booking and backfill from the waitlist.

        Returns ``(cancelled_booking, promoted_booking_or_None)``.
        Promotion scans waiting entries for the same date and service
        in FIFO order (created_at, then id); an entry qualifies when
        its resource matches the freed resource or is None (any), and
        its [earliest, latest] window contains a feasible start at or
        after the freed start.  The earliest qualifying entry is
        booked on the freed resource and marked ``booked``.  Entries
        that cannot be placed stay ``waiting`` and do not block later
        entries.
        """
        _check_id(booking_id, "booking_id")
        with self.store.transaction():
            booking = self.store.get_booking(booking_id)
            if booking.status != "confirmed":
                raise StateError(
                    f"only a confirmed booking can be cancelled, "
                    f"booking {booking_id} is {booking.status}"
                )
            cancelled = self.store.set_booking_status(
                booking_id, "cancelled"
            )
            promoted = self._promote_waitlist_locked(cancelled)
            return cancelled, promoted

    def _promote_waitlist_locked(self, freed):
        """Try to backfill a freed slot; caller holds a transaction.

        Performance: working hours, blocks, occupying bookings, and
        every customer's confirmed bookings for the date are queried
        exactly once, up front, and turned into in-memory intervals.
        Candidates are then scanned against those intervals only --
        no SQL runs per candidate or per minute -- so a long list of
        infeasible entries stays cheap.  FIFO order, skipping
        infeasible entries, and the buffer/block/customer-conflict
        rules are identical to :meth:`book` (which re-validates the
        chosen start once, inside the same transaction).
        """
        entries = self.store.list_waitlist(
            date=freed.date, status="waiting"
        )
        entries = [
            e for e in entries
            if e.service_id == freed.service_id
            and e.resource_id in (None, freed.resource_id)
        ]
        entries.sort(key=lambda e: (e.created_at or "", e.id))
        if not entries:
            return None
        try:
            service = self._active_service(freed.service_id)
            resource = self._active_resource(freed.resource_id)
        except StateError:
            return None  # nothing can be promoted onto an inactive slot

        hours = self.store.working_hours_for(
            resource.id, weekday_of(freed.date)
        )
        if hours is None:
            return None
        # Occupied intervals on the freed resource/date: date blocks
        # plus occupying bookings extended by their service buffers.
        buffer_cache: dict = {}
        occupied = [
            (block.start_minute, block.end_minute)
            for block in self.store.list_blocks(
                resource_id=resource.id, date=freed.date
            )
        ]
        for other in self._occupying_bookings(resource.id, freed.date):
            other_buffer = self._service_buffer(
                other.service_id, buffer_cache
            )
            occupied.append(
                (other.start_minute, other.occupied_end(other_buffer))
            )
        occupied.sort()
        # Customer conflicts: one query for the whole date, grouped
        # by customer (actual booking intervals, half-open).
        customer_intervals: dict = {}
        for other in self.store.list_bookings(
            date=freed.date, status="confirmed"
        ):
            customer_intervals.setdefault(other.customer_id, []).append(
                (other.start_minute, other.end_minute)
            )
        for intervals in customer_intervals.values():
            intervals.sort()

        for entry in entries:
            start = self._earliest_feasible_start(
                service, hours, occupied,
                customer_intervals.get(entry.customer_id, ()),
                low=max(entry.earliest_minute, freed.start_minute),
                high=entry.latest_minute,
            )
            if start is None:
                continue  # stays waiting; later entries may still fit
            try:
                booking = self._book_locked(
                    entry.customer_id,
                    entry.service_id,
                    freed.resource_id,
                    freed.date,
                    start,
                    notes=f"Promoted from waitlist entry {entry.id}",
                )
            except ConflictError:
                continue  # promotion failure leaves the entry waiting
            self.store.set_waitlist_status(entry.id, "booked")
            return booking
        return None

    @staticmethod
    def _earliest_feasible_start(service, hours, occupied,
                                 customer_intervals, *, low, high):
        """Earliest feasible start in [low, high], or None (in memory).

        ``occupied`` holds block/booking intervals on the resource
        (buffers included); ``customer_intervals`` holds the
        candidate customer's confirmed bookings.  Instead of scanning
        minute by minute, each infeasible start jumps to the end of
        the interval it collides with: no start before that end can
        be feasible, so the result is the exact earliest start.
        """
        duration = service.duration_minutes
        span = duration + service.buffer_minutes
        start = max(low, hours.start_minute)
        latest = min(high, hours.end_minute - span)
        while start <= latest:
            jump = None
            for interval_start, interval_end in occupied:
                if interval_start >= start + span:
                    break  # sorted: nothing later can overlap either
                if start < interval_end:
                    jump = interval_end
                    break
            if jump is None:
                for interval_start, interval_end in customer_intervals:
                    if interval_start >= start + duration:
                        break
                    if start < interval_end:
                        jump = interval_end
                        break
            if jump is None:
                return start
            start = jump  # strictly increases: overlap means end > start
        return None

    def complete(self, booking_id):
        """Mark a confirmed booking completed."""
        _check_id(booking_id, "booking_id")
        with self.store.transaction():
            booking = self.store.get_booking(booking_id)
            if booking.status != "confirmed":
                raise StateError(
                    f"only a confirmed booking can be completed, "
                    f"booking {booking_id} is {booking.status}"
                )
            return self.store.set_booking_status(booking_id, "completed")

    def no_show(self, booking_id, fee_cents=None):
        """Mark a confirmed booking as a no-show and charge the fee.

        ``fee_cents`` defaults to the booking's deposit snapshot.  A
        positive fee is recorded as a ``no_show_fee`` ledger entry in
        the same transaction as the status change; a zero fee records
        nothing.  An explicit fee may not exceed the booking's price
        snapshot (ledger-integrity cap); the booking then stays
        confirmed.
        """
        _check_id(booking_id, "booking_id")
        if fee_cents is not None:
            _check_cents(fee_cents, "fee_cents", allow_zero=True)
        with self.store.transaction():
            booking = self.store.get_booking(booking_id)
            if booking.status != "confirmed":
                raise StateError(
                    f"only a confirmed booking can be a no-show, "
                    f"booking {booking_id} is {booking.status}"
                )
            fee = booking.deposit_cents if fee_cents is None else fee_cents
            if fee > booking.price_cents:
                raise ValidationError(
                    f"no-show fee {fee} cents exceeds the booking price "
                    f"{booking.price_cents} cents"
                )
            updated = self.store.set_booking_status(booking_id, "no_show")
            if fee > 0:
                self.store.add_ledger(
                    booking.customer_id,
                    booking_id,
                    "no_show_fee",
                    fee,
                    note="No-show fee",
                )
            return updated

    def reschedule(self, booking_id, date, start_minute,
                   resource_id=None):
        """Move a confirmed booking to a new date/start/resource.

        The target is validated exactly like :meth:`book`, excluding
        the booking itself from overlap checks.  Validation happens
        before any write inside one transaction, so on failure the
        original booking is unchanged.
        """
        _check_id(booking_id, "booking_id")
        day = _check_date(date)
        start = _check_start_minute(start_minute)
        if resource_id is not None:
            _check_id(resource_id, "resource_id")
        with self.store.transaction():
            booking = self.store.get_booking(booking_id)
            if booking.status != "confirmed":
                raise StateError(
                    f"only a confirmed booking can be rescheduled, "
                    f"booking {booking_id} is {booking.status}"
                )
            service = self._active_service(booking.service_id)
            target_resource_id = (
                booking.resource_id if resource_id is None else resource_id
            )
            resource = self._active_resource(target_resource_id)
            end = start + service.duration_minutes
            problem = self._feasibility_error(
                service, resource, day, start,
                exclude_booking_id=booking_id,
            )
            if problem is not None:
                raise ConflictError(problem)
            clash = self._customer_conflict(
                booking.customer_id, day, start, end,
                exclude_booking_id=booking_id,
            )
            if clash is not None:
                raise ConflictError(
                    f"customer {booking.customer_id} already holds "
                    f"overlapping confirmed booking {clash.id} on {day}"
                )
            return self.store.update_booking_time(
                booking_id, target_resource_id, day, start, end
            )

    # -- waitlist -------------------------------------------------------------

    def join_waitlist(self, customer_id, service_id, date,
                      earliest_minute, latest_minute, resource_id=None):
        """Add a waiting entry; ``resource_id=None`` means any resource.

        The window bounds the acceptable *start* minute:
        ``earliest_minute <= start <= latest_minute``.
        """
        _check_id(customer_id, "customer_id")
        day = _check_date(date)
        earliest = _check_start_minute(earliest_minute, "earliest_minute")
        latest = _check_minutes(latest_minute, "latest_minute")
        if earliest >= latest:
            raise ValidationError(
                "earliest_minute must be before latest_minute, "
                f"got {earliest}..{latest}"
            )
        if resource_id is not None:
            _check_id(resource_id, "resource_id")
        with self.store.transaction():
            self.store.get_customer(customer_id)
            self._active_service(service_id)
            if resource_id is not None:
                self.store.get_resource(resource_id)
            return self.store.add_waitlist(
                customer_id, service_id, resource_id, day,
                earliest, latest,
            )

    def cancel_waitlist(self, entry_id):
        """Cancel a waiting (or offered) waitlist entry."""
        _check_id(entry_id, "entry_id")
        with self.store.transaction():
            entry = self.store.get_waitlist(entry_id)
            if entry.status not in ("waiting", "offered"):
                raise StateError(
                    f"waitlist entry {entry_id} is {entry.status} "
                    "and cannot be cancelled"
                )
            return self.store.set_waitlist_status(entry_id, "cancelled")

    # -- money ----------------------------------------------------------------

    def _ledger_totals(self, customer_id=None, booking_id=None):
        """Sum ledger amounts by kind for a customer and/or booking."""
        totals: dict = {}
        for entry in self.store.list_ledger(
            customer_id=customer_id, booking_id=booking_id
        ):
            totals[entry.kind] = totals.get(entry.kind, 0) + entry.amount_cents
        return totals

    def _refundable_cents(self, customer_id) -> int:
        """Money received from the customer and not yet refunded.

        Received is payments plus deposits paid; already refunded is
        refunds plus deposit refunds.  This is the hard cap for any
        further refund of either kind (ledger integrity: the business
        never pays back more than it took in).  May be negative if
        legacy rows already exceed receipts; callers treat that as
        zero headroom.
        """
        totals = self._ledger_totals(customer_id=customer_id)
        received = totals.get("payment", 0) + totals.get("deposit_paid", 0)
        refunded = totals.get("refund", 0) + totals.get(
            "deposit_refunded", 0
        )
        return received - refunded

    def record_deposit(self, booking_id, amount_cents=None, note=""):
        """Record a deposit paid against a booking.

        Defaults to the booking's deposit snapshot; the amount must
        be positive.  Partial deposits are allowed, but the cumulative
        ``deposit_paid`` total for the booking may never exceed its
        deposit snapshot.  Cancelled and no-show bookings cannot take
        a deposit.
        """
        _check_id(booking_id, "booking_id")
        if amount_cents is not None:
            _check_cents(amount_cents, "amount_cents")
        _check_notes(note, "note")
        with self.store.transaction():
            booking = self.store.get_booking(booking_id)
            if booking.status not in ("confirmed", "completed"):
                raise StateError(
                    f"cannot record a deposit for a {booking.status} "
                    f"booking {booking_id}"
                )
            amount = (
                booking.deposit_cents
                if amount_cents is None else amount_cents
            )
            _check_cents(amount, "amount_cents")  # default may be zero
            already = self._ledger_totals(
                booking_id=booking_id
            ).get("deposit_paid", 0)
            if already + amount > booking.deposit_cents:
                raise ValidationError(
                    f"deposit for booking {booking_id} would total "
                    f"{already + amount} cents, over its deposit of "
                    f"{booking.deposit_cents} cents "
                    f"({already} already paid)"
                )
            return self.store.add_ledger(
                booking.customer_id, booking_id, "deposit_paid",
                amount, note=note,
            )

    def record_deposit_refund(self, booking_id, amount_cents=None,
                              note=""):
        """Refund (part of) a booking's paid deposit to the customer.

        Only a ``cancelled`` or ``completed`` booking's deposit can be
        refunded this way (a confirmed booking still holds its
        deposit; a no-show's deposit is settled through the no-show
        fee, not a deposit refund).  ``amount_cents`` defaults to the
        deposit actually paid for this booking minus deposit refunds
        already recorded for it.  The amount may not exceed that
        remainder, nor the customer's overall refundable total
        (payments + deposits received, minus all refunds and deposit
        refunds already paid out).
        """
        _check_id(booking_id, "booking_id")
        if amount_cents is not None:
            _check_cents(amount_cents, "amount_cents")
        _check_notes(note, "note")
        with self.store.transaction():
            booking = self.store.get_booking(booking_id)
            if booking.status not in ("cancelled", "completed"):
                raise StateError(
                    f"cannot refund the deposit of a {booking.status} "
                    f"booking {booking_id}; only cancelled or completed "
                    "bookings qualify"
                )
            totals = self._ledger_totals(booking_id=booking_id)
            remaining = totals.get("deposit_paid", 0) - totals.get(
                "deposit_refunded", 0
            )
            amount = remaining if amount_cents is None else amount_cents
            _check_cents(amount, "amount_cents")  # default may be <= 0
            if amount > remaining:
                raise ValidationError(
                    f"deposit refund {amount} cents exceeds the "
                    f"{max(remaining, 0)} cents of deposit still held "
                    f"for booking {booking_id}"
                )
            refundable = self._refundable_cents(booking.customer_id)
            if amount > refundable:
                raise ValidationError(
                    f"deposit refund {amount} cents exceeds the "
                    f"{max(refundable, 0)} cents received from customer "
                    f"{booking.customer_id} and not yet refunded"
                )
            return self.store.add_ledger(
                booking.customer_id, booking_id, "deposit_refunded",
                amount, note=note,
            )

    def _record_money(self, customer_id, amount_cents, booking_id,
                      note, kind):
        _check_id(customer_id, "customer_id")
        _check_cents(amount_cents, "amount_cents")
        _check_notes(note, "note")
        if booking_id is not None:
            _check_id(booking_id, "booking_id")
        with self.store.transaction():
            self.store.get_customer(customer_id)
            if booking_id is not None:
                booking = self.store.get_booking(booking_id)
                if booking.customer_id != customer_id:
                    raise ValidationError(
                        f"booking {booking_id} does not belong to "
                        f"customer {customer_id}"
                    )
            if kind == "refund":
                refundable = self._refundable_cents(customer_id)
                if amount_cents > refundable:
                    raise ValidationError(
                        f"refund {amount_cents} cents exceeds the "
                        f"{max(refundable, 0)} cents received from "
                        f"customer {customer_id} and not yet refunded"
                    )
            return self.store.add_ledger(
                customer_id, booking_id, kind, amount_cents, note=note
            )

    def record_payment(self, customer_id, amount_cents,
                       booking_id=None, note=""):
        """Record a payment received from a customer."""
        return self._record_money(
            customer_id, amount_cents, booking_id, note, "payment"
        )

    def record_refund(self, customer_id, amount_cents,
                      booking_id=None, note=""):
        """Record a refund paid back to a customer.

        Capped at the total actually received from the customer
        (payments + deposits paid) minus refunds and deposit refunds
        already paid out.
        """
        return self._record_money(
            customer_id, amount_cents, booking_id, note, "refund"
        )

    def customer_balance(self, customer_id):
        """Cents owed by the customer (negative means credit).

        Completed-booking prices + no-show fees - payments
        - deposits paid + deposits refunded + refunds.  Confirmed
        (future) bookings do not count until completed.
        """
        _check_id(customer_id, "customer_id")
        self.store.get_customer(customer_id)  # NotFoundError if absent
        balance = 0
        for booking in self.store.list_bookings(
            customer_id=customer_id, status="completed"
        ):
            balance += booking.price_cents
        signs = {
            "no_show_fee": +1,
            "payment": -1,
            "deposit_paid": -1,
            "deposit_refunded": +1,
            "refund": +1,
        }
        for entry in self.store.list_ledger(customer_id=customer_id):
            balance += signs.get(entry.kind, 0) * entry.amount_cents
        return balance

    # -- reporting --------------------------------------------------------------

    def dashboard(self, today):
        """Headline figures as of ``today`` (ISO date string).

        ``bookings_today`` counts today's non-cancelled bookings;
        ``upcoming_7d`` counts confirmed bookings in the 7-day window
        ``[today, today + 7 days)``; ``revenue_completed_cents`` is
        all-time completed-booking revenue; ``no_show_rate`` is
        no-shows over completed + no-shows (0.0 when there are none).
        """
        day = _check_date(today, "today")
        counts = self.store.counts()
        todays = [
            b for b in self.store.list_bookings(date=day)
            if b.status != "cancelled"
        ]
        # Near the top of the supported date range the 7-day horizon
        # falls in 2101, which the store rejects; clamp the query end
        # to 2100-12-31 (no booking can exist past it) while keeping
        # the unclamped horizon for the window filter.
        horizon = (_parse_iso(day) + timedelta(days=7)).isoformat()
        query_end = min(horizon, "2100-12-31")
        upcoming = [
            b for b in self.store.list_bookings(
                start_date=day, end_date=query_end, status="confirmed"
            )
            if b.date < horizon  # end_date is inclusive in the store
        ]
        completed = self.store.list_bookings(status="completed")
        no_shows = self.store.list_bookings(status="no_show")
        decided = len(completed) + len(no_shows)
        return {
            "customers": counts.get("customers", 0),
            "services": counts.get("services", 0),
            "resources": counts.get("resources", 0),
            "bookings": counts.get("bookings", 0),
            "waitlist_waiting": counts.get("waitlist_waiting", 0),
            "bookings_today": len(todays),
            "upcoming_7d": len(upcoming),
            "revenue_completed_cents": sum(
                b.price_cents for b in completed
            ),
            "no_show_rate": (
                len(no_shows) / decided if decided else 0.0
            ),
        }

    def utilization(self, start_date, end_date):
        """Per-resource utilization over an inclusive date range.

        ``working_minutes`` comes from weekly hours over the range
        minus the parts covered by blocks; ``booked_minutes`` sums
        confirmed + completed booking durations (buffers excluded);
        ``utilization`` is booked/working clamped to 0..1 (0.0 when
        there are no working minutes); ``revenue_cents`` sums
        completed prices; ``bookings`` counts confirmed + completed.
        The range may span at most 366 days.
        """
        start = _parse_iso(_check_date(start_date, "start_date"))
        end = _parse_iso(_check_date(end_date, "end_date"))
        if end < start:
            raise ValidationError(
                f"end_date {end_date} is before start_date {start_date}"
            )
        span = (end - start).days + 1
        if span > _MAX_RANGE_DAYS:
            raise ValidationError(
                f"date range must be at most {_MAX_RANGE_DAYS} days, "
                f"got {span}"
            )

        bookings = self.store.list_bookings(
            start_date=start.isoformat(), end_date=end.isoformat()
        )
        rows = []
        for resource in sorted(
            self.store.list_resources(), key=lambda r: r.id
        ):
            working = self._working_minutes(resource.id, start, end)
            mine = [
                b for b in bookings
                if b.resource_id == resource.id
                and b.status in OCCUPYING_STATUSES
            ]
            booked = sum(b.end_minute - b.start_minute for b in mine)
            rows.append({
                "resource_id": resource.id,
                "name": resource.name,
                "working_minutes": working,
                "booked_minutes": booked,
                "utilization": (
                    min(1.0, booked / working) if working > 0 else 0.0
                ),
                "revenue_cents": sum(
                    b.price_cents for b in mine
                    if b.status == "completed"
                ),
                "bookings": len(mine),
            })
        return rows

    def _working_minutes(self, resource_id, start, end) -> int:
        """Weekly-hours minutes in [start, end] minus blocked overlap."""
        hours_by_weekday = {
            h.weekday: h
            for h in self.store.list_working_hours(
                resource_id=resource_id
            )
        }
        blocks_by_date: dict[str, list] = {}
        for block in self.store.list_blocks(resource_id=resource_id):
            blocks_by_date.setdefault(block.date, []).append(block)

        total = 0
        day = start
        while day <= end:
            hours = hours_by_weekday.get(day.weekday())
            if hours is not None:
                # Merge block intervals clipped to working hours so
                # overlapping blocks are never subtracted twice.
                clipped = []
                for block in blocks_by_date.get(day.isoformat(), []):
                    lo = max(block.start_minute, hours.start_minute)
                    hi = min(block.end_minute, hours.end_minute)
                    if lo < hi:
                        clipped.append((lo, hi))
                blocked = 0
                merged_end = None
                for lo, hi in sorted(clipped):
                    if merged_end is None or lo > merged_end:
                        blocked += hi - lo
                        merged_end = hi
                    elif hi > merged_end:
                        blocked += hi - merged_end
                        merged_end = hi
                total += max(
                    0,
                    (hours.end_minute - hours.start_minute) - blocked,
                )
            day += timedelta(days=1)
        return total

    def reminders(self, date):
        """Confirmed bookings on ``date``, in start order."""
        day = _check_date(date)
        return self.store.list_bookings(date=day, status="confirmed")

    # -- demo seeding -----------------------------------------------------------

    def seed_demo(self, today):
        """Seed fictional, labelled demo data around ``today``.

        Idempotent: if demo customers already exist, nothing is
        created and the report has ``seeded`` False with zero counts.
        Otherwise creates demo customers, services, resources with
        Monday-Saturday hours, bookings on the next working days,
        one waitlist entry, and ledger entries, all in one
        transaction.  Counts in the report are rows created by this
        call.
        """
        day = _parse_iso(_check_date(today, "today"))
        empty = {
            "seeded": False,
            "customers": 0,
            "services": 0,
            "resources": 0,
            "bookings": 0,
            "waitlist": 0,
            "ledger_entries": 0,
        }
        with self.store.transaction():
            already = any(
                _DEMO_MARKER in customer.name
                for customer in self.store.list_customers()
            )
            if already:
                return empty

            customers = [
                self.create_customer(
                    f"Demo Customer {label} {_DEMO_MARKER}",
                    email=f"demo-{label.lower()}@example.invalid",
                    notes="Fictional demo customer.",
                )
                for label in ("A", "B", "C")
            ]
            haircut = self.create_service(
                f"Demo Haircut {_DEMO_MARKER}", 45, 6000,
                buffer_minutes=10, deposit_cents=1000,
            )
            consult = self.create_service(
                f"Demo Consultation {_DEMO_MARKER}", 30, 9000,
                buffer_minutes=5, deposit_cents=2000,
            )
            stylist = self.create_resource(
                f"Demo Stylist {_DEMO_MARKER}", kind="staff"
            )
            room = self.create_resource(
                f"Demo Room {_DEMO_MARKER}", kind="room"
            )
            for resource in (stylist, room):
                for weekday in range(6):  # Monday..Saturday
                    self.set_hours(resource.id, weekday, 540, 1020)

            def next_working(offset_days):
                # Clamp to the top of the supported date range so
                # seeding near 2100-12-31 still works (demo bookings
                # then share the last working day at different times).
                last_day = _date(2100, 12, 31)
                candidate = min(day + timedelta(days=offset_days), last_day)
                while candidate.weekday() == 6:  # skip Sunday
                    if candidate >= last_day:
                        candidate -= timedelta(days=1)
                    else:
                        candidate += timedelta(days=1)
                return candidate.isoformat()

            first = self._book_locked(
                customers[0].id, haircut.id, stylist.id,
                next_working(0), 600,
                notes="Fictional demo booking.",
            )
            self._book_locked(
                customers[1].id, consult.id, room.id,
                next_working(1), 660,
                notes="Fictional demo booking.",
            )
            done = self._book_locked(
                customers[2].id, haircut.id, stylist.id,
                next_working(2), 780,
                notes="Fictional demo booking.",
            )
            self.store.set_booking_status(done.id, "completed")
            self.join_waitlist(
                customers[1].id, haircut.id, next_working(0),
                540, 720, resource_id=None,
            )
            ledger = [
                self.record_deposit(first.id),
                self.record_payment(
                    customers[2].id, done.price_cents,
                    booking_id=done.id,
                    note="Fictional demo payment.",
                ),
            ]
            return {
                "seeded": True,
                "customers": len(customers),
                "services": 2,
                "resources": 2,
                "bookings": 3,
                "waitlist": 1,
                "ledger_entries": len(ledger),
            }
