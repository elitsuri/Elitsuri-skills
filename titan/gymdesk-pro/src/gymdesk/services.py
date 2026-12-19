"""Business rules for GymDesk Pro (``GymService``).

The service layer sits between the store and every write path (CLI,
web UI, CSV import).  It owns the rules that span more than one row:

- a member may hold only one active/frozen subscription covering any
  given day (inclusive date ranges, checked on creation and again
  after a freeze extends the end date);
- freezing is capped (1..90 days per freeze, 180 frozen days total);
- class booking respects capacity, with a first-come waitlist that is
  promoted atomically (earliest still-eligible member) when a seat
  is freed by a cancellation or a no-show;
- check-ins require an active subscription covering that day, are
  limited to one per member per day, and honour a plan's optional
  ``max_checkins`` allowance for the subscription term;
- money is integer cents; the full subscription price is due at
  ``start_on`` (v1 has no installment schedule), so arrears are simply
  ``max(0, price - payments)``.

Every check-then-write sequence runs inside one
``Store.transaction()`` (a re-entrant ``BEGIN IMMEDIATE`` block), so a
concurrent writer on another connection cannot double-book a class,
double-subscribe a member, or double check-in between the check and
the write.

Documented decisions where the SPEC leaves a choice:

- ``arrears(as_of)`` counts only payments with ``paid_on <= as_of``:
  it is an as-of snapshot, so a future-dated payment does not reduce
  arrears reported for an earlier date.  ``subscription_balance``
  counts every payment by default, or only payments up to its
  optional ``as_of`` argument.
- ``revenue`` counts every subscription started in the range,
  including later-cancelled ones, at its price snapshot.
- ``class_utilization`` fill percentage counts ``booked + attended``
  seats (the same seats that count against capacity when booking);
  a ``no_show`` therefore frees the seat, and marking a booking
  ``no_show`` promotes the waitlist in the same transaction, exactly
  like cancelling a booked seat.
- Waitlist promotion re-checks eligibility at promotion time: the
  member must still be active with an active subscription covering
  the session date.  Ineligible waitlisted bookings (archived
  member, expired/frozen/cancelled or non-covering subscription)
  are skipped and stay waitlisted, never cancelled; the earliest
  eligible booking is promoted.  A newcomer booking while a seat is
  free first triggers the same promotion, so an eligible waitlisted
  member can never be queue-jumped; if only ineligible bookings are
  waiting, the newcomer may take the seat.
- A session may run past midnight (``start_time + duration_min``);
  trainer-overlap checks compare absolute intervals, so a session
  spilling past midnight conflicts with early sessions the next day
  (and vice versa).  Back-to-back sessions do not overlap.
- Reporting windows (dashboard week, expiring horizon, inactive
  look-back) are clamped to the supported date range
  2000-01-01..2100-12-31 instead of raising at boundary dates.
- ``active_subscription_on`` raises :class:`NotFoundError` for an
  unknown member instead of returning ``None``.

Only the Python standard library is used.  No personal data appears
anywhere; demo data is fictional and DEMO-prefixed.
"""

from __future__ import annotations

from datetime import date, timedelta

from .domain import (
    add_days,
    days_between,
    iter_periods,
    period_of,
    validate_cents,
    validate_choice,
    validate_date,
    validate_id,
    validate_int_range,
    validate_period,
    validate_text,
    validate_time,
)
from .errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)

__all__ = ["GymService"]

_MEMBER_STATUSES = ("active", "archived")
_PLAN_STATUSES = ("active", "archived")
_TRAINER_STATUSES = ("active", "archived")
_CHECKIN_METHODS = ("manual", "card", "app", "other")
_PAYMENT_METHODS = ("bank", "cash", "card", "cheque", "other")
_BLOCKING_SUB_STATUSES = ("active", "frozen")
_ARREARS_SUB_STATUSES = ("active", "frozen", "expired")
_NON_CANCELLED_BOOKINGS = ("booked", "waitlisted", "attended", "no_show")

_MAX_FREEZE_DAYS = 90
_MAX_FROZEN_TOTAL_DAYS = 180
_MAX_WITHIN_DAYS = 3650
_MAX_INACTIVE_DAYS = 3650


def _safe_repr(value: object) -> str:
    """Repr that cannot leak huge-integer conversion errors."""
    try:
        text = repr(value)
    except Exception:  # pragma: no cover - defensive
        return f"<{type(value).__name__}>"
    if len(text) > 120:
        return text[:117] + "..."
    return text


def _check_id(value: object, field: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValidationError(
            f"{field} must be a positive integer, got {_safe_repr(value)}"
        )
    return validate_id(value, field)


def _check_date(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string, got {_safe_repr(value)}"
        )
    return validate_date(value, field)


def _check_period(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a YYYY-MM period string, "
            f"got {_safe_repr(value)}"
        )
    return validate_period(value)


def _check_int_range(value: object, field: str, lo: int, hi: int) -> int:
    if type(value) is not int:
        raise ValidationError(
            f"{field} must be an integer, got {_safe_repr(value)}"
        )
    return validate_int_range(value, field, lo, hi)


def _check_cents(value: object, field: str, *, allow_zero: bool) -> int:
    if type(value) is not int:
        raise ValidationError(
            f"{field} must be integer cents, got {_safe_repr(value)}"
        )
    return validate_cents(value, field, allow_zero=allow_zero)


def _check_choice(value: object, field: str, choices: tuple) -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be one of {', '.join(choices)}, "
            f"got {_safe_repr(value)}"
        )
    return validate_choice(value, field, choices)


def _check_text(value: object, field: str, *, required: bool = True) -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a string, got {_safe_repr(value)}"
        )
    return validate_text(value, field, required=required)


def _overlaps(a_start: str, a_end: str, b_start: str, b_end: str) -> bool:
    """Inclusive ISO-date range overlap (lexicographic = chronological)."""
    return a_start <= b_end and b_start <= a_end


def _minutes(time_str: str) -> int:
    hours, minutes = time_str.split(":")
    return int(hours) * 60 + int(minutes)


_MIN_DATE = "2000-01-01"
_MAX_DATE = "2100-12-31"


def _add_days_clamped(date_str: str, n: int) -> str:
    """``date_str`` shifted by ``n`` days, clamped to 2000..2100.

    Reporting windows (expiring horizon, inactive look-back,
    dashboard week) must not raise ``ValidationError`` merely
    because ``as_of`` sits on a boundary date such as 2100-12-31
    with a 3650-day horizon, or 2000-01-01 with a look-back window;
    the window simply ends at the supported range edge.  ``n`` is
    always a small, already range-checked int at the call sites.
    """
    result = date.fromisoformat(date_str) + timedelta(days=n)
    if result.isoformat() < _MIN_DATE:
        return _MIN_DATE
    if result.isoformat() > _MAX_DATE:
        return _MAX_DATE
    return result.isoformat()


def _absolute_interval(session_on: str, start_time: str,
                       duration_min: int) -> tuple:
    """(start, end) in absolute minutes, for cross-midnight overlap.

    Anchoring on the date ordinal makes a 23:30 session running 60
    minutes overlap a 00:15 session dated the next day.
    """
    start = date.fromisoformat(session_on).toordinal() * 1440 \
        + _minutes(start_time)
    return start, start + duration_min


class GymService:
    """Business-rule layer over a :class:`~gymdesk.store.Store`."""

    def __init__(self, store) -> None:
        if store is None:
            raise ValidationError("store is required")
        self.store = store

    # ------------------------------------------------------------------
    # Thin validated creation passthroughs
    #
    # Each accepts an optional ``status`` so CSV/web create-plus-status
    # is one atomic operation: the status is validated *before*
    # creation, and creation plus status application run in a single
    # transaction, so an invalid status never leaves a row behind.
    # ------------------------------------------------------------------

    def create_member(self, name, email="", phone="", joined_on=None,
                      status="active"):
        """Create a member; ``joined_on`` defaults to today."""
        status = _check_choice(status, "status", _MEMBER_STATUSES)
        if joined_on is None:
            joined_on = date.today().isoformat()
        joined_on = _check_date(joined_on, "joined_on")
        with self.store.transaction():
            member = self.store.add_member(
                name=name, email=email, phone=phone, joined_on=joined_on
            )
            if status != member.status:
                member = self.store.set_member_status(member.id, status)
            return member

    def create_plan(self, name, duration_days, price_cents,
                    max_checkins=0, status="active"):
        """Create a membership plan (price in integer cents)."""
        status = _check_choice(status, "status", _PLAN_STATUSES)
        with self.store.transaction():
            plan = self.store.add_plan(
                name=name,
                duration_days=duration_days,
                price_cents=price_cents,
                max_checkins=max_checkins,
            )
            if status != plan.status:
                plan = self.store.set_plan_status(plan.id, status)
            return plan

    def create_trainer(self, name, specialty="", status="active"):
        """Create a trainer."""
        status = _check_choice(status, "status", _TRAINER_STATUSES)
        with self.store.transaction():
            trainer = self.store.add_trainer(name=name, specialty=specialty)
            if status != trainer.status:
                trainer = self.store.set_trainer_status(trainer.id, status)
            return trainer

    # Archiving is the retirement path for existing rows (nothing is
    # ever deleted).  It only flips the status: history, existing
    # subscriptions/sessions and bookings are untouched, but the
    # archived member/plan/trainer can no longer start anything new
    # (subscribe, be subscribed to, run sessions, book, check in),
    # and an archived member is skipped by waitlist promotion.
    # Archiving an already-archived row is an idempotent no-op that
    # returns the row, so a retried command is safe.  Unknown ids
    # raise NotFoundError.  There is deliberately no unarchive in
    # v1; ``--status`` list filters show archived rows.

    def archive_member(self, member_id):
        """Archive an existing member; return the updated member."""
        member_id = _check_id(member_id, "member_id")
        with self.store.transaction():
            self.store.get_member(member_id)
            return self.store.set_member_status(member_id, "archived")

    def archive_plan(self, plan_id):
        """Archive an existing plan; return the updated plan."""
        plan_id = _check_id(plan_id, "plan_id")
        with self.store.transaction():
            self.store.get_plan(plan_id)
            return self.store.set_plan_status(plan_id, "archived")

    def archive_trainer(self, trainer_id):
        """Archive an existing trainer; return the updated trainer."""
        trainer_id = _check_id(trainer_id, "trainer_id")
        with self.store.transaction():
            self.store.get_trainer(trainer_id)
            return self.store.set_trainer_status(trainer_id, "archived")

    # ------------------------------------------------------------------
    # Subscriptions
    # ------------------------------------------------------------------

    def _blocking_overlap(self, member_id, start_on, end_on,
                          exclude_id=None):
        """First active/frozen subscription overlapping the range."""
        for sub in self.store.list_subscriptions(member_id=member_id):
            if sub.id == exclude_id:
                continue
            if sub.status not in _BLOCKING_SUB_STATUSES:
                continue
            if _overlaps(start_on, end_on, sub.start_on, sub.end_on):
                return sub
        return None

    def create_subscription(self, member_id, plan_id, start_on):
        """Subscribe an active member to an active plan.

        ``end_on`` is ``start_on + duration_days - 1`` (the start day
        counts as day one) and the price is snapshotted from the plan.
        No other active/frozen subscription of the member may overlap
        the inclusive range.
        """
        member_id = _check_id(member_id, "member_id")
        plan_id = _check_id(plan_id, "plan_id")
        start_on = _check_date(start_on, "start_on")
        with self.store.transaction():
            member = self.store.get_member(member_id)
            if member.status != "active":
                raise StateError(
                    f"member {member_id} is {member.status}; "
                    "only active members can subscribe"
                )
            plan = self.store.get_plan(plan_id)
            if plan.status != "active":
                raise StateError(
                    f"plan {plan_id} is {plan.status}; "
                    "only active plans can be subscribed to"
                )
            end_on = add_days(start_on, plan.duration_days - 1)
            clash = self._blocking_overlap(member_id, start_on, end_on)
            if clash is not None:
                raise ConflictError(
                    f"member {member_id} already has subscription "
                    f"{clash.id} ({clash.status}) covering "
                    f"{clash.start_on}..{clash.end_on}, which overlaps "
                    f"{start_on}..{end_on}"
                )
            return self.store.add_subscription(
                member_id=member_id,
                plan_id=plan_id,
                start_on=start_on,
                end_on=end_on,
                price_cents=plan.price_cents,
                status="active",
            )

    def freeze_subscription(self, subscription_id, days):
        """Freeze an active subscription, extending its end date.

        ``days`` is 1..90 per freeze and the lifetime frozen total is
        capped at 180 days.  The extended range is re-checked against
        the member's other active/frozen subscriptions; on conflict
        nothing changes.
        """
        subscription_id = _check_id(subscription_id, "subscription_id")
        days = _check_int_range(days, "days", 1, _MAX_FREEZE_DAYS)
        with self.store.transaction():
            sub = self.store.get_subscription(subscription_id)
            if sub.status != "active":
                raise StateError(
                    f"subscription {subscription_id} is {sub.status}; "
                    "only an active subscription can be frozen"
                )
            new_total = sub.frozen_days_total + days
            if new_total > _MAX_FROZEN_TOTAL_DAYS:
                raise StateError(
                    f"subscription {subscription_id} has already been "
                    f"frozen for {sub.frozen_days_total} days; freezing "
                    f"{days} more would exceed the "
                    f"{_MAX_FROZEN_TOTAL_DAYS}-day cap"
                )
            new_end = add_days(sub.end_on, days)
            clash = self._blocking_overlap(
                sub.member_id, sub.start_on, new_end,
                exclude_id=sub.id,
            )
            if clash is not None:
                raise ConflictError(
                    f"extending subscription {subscription_id} to "
                    f"{new_end} would overlap subscription {clash.id} "
                    f"({clash.status}) covering "
                    f"{clash.start_on}..{clash.end_on}"
                )
            return self.store.update_subscription(
                subscription_id,
                status="frozen",
                end_on=new_end,
                frozen_days_total=new_total,
            )

    def unfreeze_subscription(self, subscription_id):
        """Return a frozen subscription to active."""
        subscription_id = _check_id(subscription_id, "subscription_id")
        with self.store.transaction():
            sub = self.store.get_subscription(subscription_id)
            if sub.status != "frozen":
                raise StateError(
                    f"subscription {subscription_id} is {sub.status}; "
                    "only a frozen subscription can be unfrozen"
                )
            return self.store.update_subscription(
                subscription_id, status="active"
            )

    def cancel_subscription(self, subscription_id):
        """Cancel an active or frozen subscription."""
        subscription_id = _check_id(subscription_id, "subscription_id")
        with self.store.transaction():
            sub = self.store.get_subscription(subscription_id)
            if sub.status not in _BLOCKING_SUB_STATUSES:
                raise StateError(
                    f"subscription {subscription_id} is {sub.status}; "
                    "only an active or frozen subscription can be "
                    "cancelled"
                )
            return self.store.update_subscription(
                subscription_id, status="cancelled"
            )

    def expire_subscriptions(self, as_of) -> int:
        """Expire active subscriptions whose end date is before as_of.

        Frozen subscriptions never auto-expire.  A subscription ending
        exactly on ``as_of`` is still active that day.  Returns the
        number expired by this call (idempotent).
        """
        as_of = _check_date(as_of, "as_of")
        expired = 0
        with self.store.transaction():
            for sub in self.store.list_subscriptions(status="active"):
                if sub.end_on < as_of:
                    self.store.update_subscription(
                        sub.id, status="expired"
                    )
                    expired += 1
        return expired

    def _active_covering(self, member_id, on_date):
        """Active subscription covering a date, or None (no checks)."""
        candidates = [
            sub
            for sub in self.store.list_subscriptions(
                member_id=member_id, status="active"
            )
            if sub.start_on <= on_date <= sub.end_on
        ]
        if not candidates:
            return None
        # Service rules prevent two covering subscriptions; if rows
        # were written directly to the store, pick deterministically.
        candidates.sort(key=lambda s: (s.start_on, s.id))
        return candidates[0]

    def active_subscription_on(self, member_id, on_date):
        """The member's active subscription covering ``on_date``.

        Returns ``None`` when no active subscription covers the date
        (frozen subscriptions do not count).  Unknown members raise
        :class:`NotFoundError`.
        """
        member_id = _check_id(member_id, "member_id")
        on_date = _check_date(on_date, "on_date")
        self.store.get_member(member_id)
        return self._active_covering(member_id, on_date)

    # ------------------------------------------------------------------
    # Class sessions and bookings
    # ------------------------------------------------------------------

    def create_session(self, trainer_id, title, session_on, start_time,
                       duration_min, capacity, room=""):
        """Schedule a class session for an active trainer.

        The trainer may not have another session overlapping in
        absolute time: a session running past midnight conflicts
        with early sessions the next day, and an early session
        conflicts with the previous day's spill-over.  Back-to-back
        sessions are allowed.
        """
        trainer_id = _check_id(trainer_id, "trainer_id")
        title = _check_text(title, "title")
        session_on = _check_date(session_on, "session_on")
        if not isinstance(start_time, str):
            raise ValidationError(
                f"start_time must be an HH:MM string, "
                f"got {_safe_repr(start_time)}"
            )
        start_time = validate_time(start_time, "start_time")
        duration_min = _check_int_range(
            duration_min, "duration_min", 5, 480
        )
        capacity = _check_int_range(capacity, "capacity", 1, 500)
        room = _check_text(room, "room", required=False)
        new_start, new_end = _absolute_interval(
            session_on, start_time, duration_min)
        with self.store.transaction():
            trainer = self.store.get_trainer(trainer_id)
            if trainer.status != "active":
                raise StateError(
                    f"trainer {trainer_id} is {trainer.status}; "
                    "only active trainers can run sessions"
                )
            # All of the trainer's sessions, not just this date's:
            # absolute intervals catch previous/next-day spill-over
            # across midnight in both directions.
            for other in self.store.list_sessions(
                trainer_id=trainer_id
            ):
                other_start, other_end = _absolute_interval(
                    other.session_on, other.start_time,
                    other.duration_min)
                if new_start < other_end and other_start < new_end:
                    raise ConflictError(
                        f"trainer {trainer_id} already runs session "
                        f"{other.id} on {other.session_on} at "
                        f"{other.start_time} for {other.duration_min} "
                        "minutes, which overlaps this session"
                    )
            return self.store.add_session(
                trainer_id=trainer_id,
                title=title,
                session_on=session_on,
                start_time=start_time,
                duration_min=duration_min,
                capacity=capacity,
                room=room,
            )

    def _waitlist_eligible(self, booking, session) -> bool:
        """True when a waitlisted booking may be promoted right now.

        Eligibility is re-checked at promotion time, not frozen at
        booking time: the member must still be active and hold an
        active subscription covering the session date (a frozen,
        expired, cancelled or non-covering subscription, or an
        archived member, is not eligible).
        """
        try:
            member = self.store.get_member(booking.member_id)
        except NotFoundError:
            return False
        if member.status != "active":
            return False
        return self._active_covering(
            booking.member_id, session.session_on) is not None

    def _promote_waitlist(self, session) -> list:
        """Fill free seats from the waitlist, earliest eligible first.

        Must be called inside ``Store.transaction()``.  Ineligible
        waitlisted bookings are skipped and stay waitlisted (never
        cancelled); promotion continues to the next eligible booking
        while seats remain.  Returns the promoted bookings.
        """
        promoted = []
        while True:
            bookings = self.store.list_bookings(session_id=session.id)
            taken = sum(
                1 for b in bookings
                if b.status in ("booked", "attended")
            )
            if taken >= session.capacity:
                return promoted
            waitlisted = sorted(
                (b for b in bookings if b.status == "waitlisted"),
                key=lambda b: b.id,
            )
            nxt = next(
                (b for b in waitlisted
                 if self._waitlist_eligible(b, session)),
                None,
            )
            if nxt is None:
                return promoted
            promoted.append(
                self.store.set_booking_status(nxt.id, "booked"))

    def book_class(self, session_id, member_id, booked_on=None):
        """Book a member into a session, waitlisting when full.

        The member must be active with an active subscription
        covering the session date, and must not already hold a
        non-cancelled booking for the session.  ``booked_on``
        defaults to the session date.

        Fairness: if a seat is free while eligible members are
        waitlisted (for example a seat freed before this rule, or
        by direct store writes), those members are promoted first,
        in the same transaction; the newcomer is booked only if a
        seat still remains, and waitlisted otherwise.  Ineligible
        waitlisted bookings do not block the newcomer.
        """
        session_id = _check_id(session_id, "session_id")
        member_id = _check_id(member_id, "member_id")
        if booked_on is not None:
            booked_on = _check_date(booked_on, "booked_on")
        with self.store.transaction():
            session = self.store.get_session(session_id)
            member = self.store.get_member(member_id)
            if member.status != "active":
                raise StateError(
                    f"member {member_id} is {member.status}; "
                    "only active members can book classes"
                )
            if self._active_covering(member_id, session.session_on) is None:
                raise StateError(
                    f"member {member_id} has no active subscription "
                    f"covering {session.session_on}"
                )
            bookings = self.store.list_bookings(session_id=session_id)
            for booking in bookings:
                if (
                    booking.member_id == member_id
                    and booking.status in _NON_CANCELLED_BOOKINGS
                ):
                    raise ConflictError(
                        f"member {member_id} already has booking "
                        f"{booking.id} ({booking.status}) for "
                        f"session {session_id}"
                    )
            # Fairness: eligible waitlisted members take any free
            # seat before this newcomer is considered.
            self._promote_waitlist(session)
            bookings = self.store.list_bookings(session_id=session_id)
            taken = sum(
                1 for b in bookings
                if b.status in ("booked", "attended")
            )
            status = "booked" if taken < session.capacity else "waitlisted"
            return self.store.add_booking(
                session_id=session_id,
                member_id=member_id,
                status=status,
                booked_on=booked_on or session.session_on,
            )

    def cancel_booking(self, booking_id):
        """Cancel a booked/waitlisted booking.

        Cancelling a booked seat promotes the earliest *eligible*
        waitlisted booking (lowest id; ineligible bookings are
        skipped and stay waitlisted) to booked in the same
        transaction.  Returns the cancelled booking.
        """
        booking_id = _check_id(booking_id, "booking_id")
        with self.store.transaction():
            booking = self.store.get_booking(booking_id)
            if booking.status not in ("booked", "waitlisted"):
                raise StateError(
                    f"booking {booking_id} is {booking.status}; "
                    "only a booked or waitlisted booking can be "
                    "cancelled"
                )
            was_booked = booking.status == "booked"
            cancelled = self.store.set_booking_status(
                booking_id, "cancelled"
            )
            if was_booked:
                session = self.store.get_session(booking.session_id)
                self._promote_waitlist(session)
            return cancelled

    def mark_attendance(self, booking_id, attended=True):
        """Mark a booked booking attended (or no-show).

        A no-show frees the seat, so the earliest eligible
        waitlisted booking is promoted in the same transaction,
        exactly as when a booked seat is cancelled; ineligible
        waitlisted bookings are skipped and stay waitlisted.
        Attended bookings keep holding their seat.
        """
        booking_id = _check_id(booking_id, "booking_id")
        if type(attended) is not bool:
            raise ValidationError(
                f"attended must be a boolean, got {_safe_repr(attended)}"
            )
        with self.store.transaction():
            booking = self.store.get_booking(booking_id)
            if booking.status != "booked":
                raise StateError(
                    f"booking {booking_id} is {booking.status}; "
                    "only a booked booking can be marked attended "
                    "or no-show"
                )
            updated = self.store.set_booking_status(
                booking_id, "attended" if attended else "no_show"
            )
            if not attended:
                session = self.store.get_session(booking.session_id)
                self._promote_waitlist(session)
            return updated

    # ------------------------------------------------------------------
    # Check-ins
    # ------------------------------------------------------------------

    def check_in(self, member_id, checked_on, method="manual"):
        """Check a member in for one day.

        Requires an active member with an active subscription
        covering ``checked_on``.  One check-in per member per day.
        When the plan sets ``max_checkins > 0``, check-ins inside the
        subscription term must stay below that allowance.
        """
        member_id = _check_id(member_id, "member_id")
        checked_on = _check_date(checked_on, "checked_on")
        method = _check_choice(method, "method", _CHECKIN_METHODS)
        with self.store.transaction():
            member = self.store.get_member(member_id)
            if member.status != "active":
                raise StateError(
                    f"member {member_id} is {member.status}; "
                    "only active members can check in"
                )
            sub = self._active_covering(member_id, checked_on)
            if sub is None:
                raise StateError(
                    f"member {member_id} has no active subscription "
                    f"covering {checked_on}"
                )
            history = self.store.list_checkins(member_id=member_id)
            for entry in history:
                if entry.checked_on == checked_on:
                    raise ConflictError(
                        f"member {member_id} already checked in on "
                        f"{checked_on}"
                    )
            plan = self.store.get_plan(sub.plan_id)
            if plan.max_checkins > 0:
                used = sum(
                    1 for entry in history
                    if sub.start_on <= entry.checked_on <= sub.end_on
                )
                if used >= plan.max_checkins:
                    raise StateError(
                        f"member {member_id} has used all "
                        f"{plan.max_checkins} check-ins included in "
                        f"plan {plan.id} for subscription {sub.id}"
                    )
            return self.store.add_checkin(
                member_id=member_id,
                checked_on=checked_on,
                method=method,
            )

    # ------------------------------------------------------------------
    # Payments, balances, arrears
    # ------------------------------------------------------------------

    def record_payment(self, subscription_id, amount_cents, paid_on,
                       method="card", reference=""):
        """Record a payment against a non-cancelled subscription.

        Overpayment is allowed and shows up as a positive balance
        (credit) in :meth:`subscription_balance`.
        """
        subscription_id = _check_id(subscription_id, "subscription_id")
        amount_cents = _check_cents(
            amount_cents, "amount_cents", allow_zero=False
        )
        paid_on = _check_date(paid_on, "paid_on")
        method = _check_choice(method, "method", _PAYMENT_METHODS)
        reference = _check_text(reference, "reference", required=False)
        with self.store.transaction():
            sub = self.store.get_subscription(subscription_id)
            if sub.status == "cancelled":
                raise StateError(
                    f"subscription {subscription_id} is cancelled; "
                    "payments cannot be recorded against it"
                )
            return self.store.add_payment(
                subscription_id=subscription_id,
                amount_cents=amount_cents,
                paid_on=paid_on,
                method=method,
                reference=reference,
            )

    def _paid_cents(self, subscription_id, as_of=None) -> int:
        total = 0
        for payment in self.store.list_payments(
            subscription_id=subscription_id
        ):
            if as_of is None or payment.paid_on <= as_of:
                total += payment.amount_cents
        return total

    def subscription_balance(self, subscription_id, as_of=None) -> dict:
        """Price, paid total, balance (paid - price) and arrears.

        By default every payment counts.  With ``as_of``, only
        payments with ``paid_on <= as_of`` count, so an as-of report
        never credits a payment that had not happened yet.
        """
        subscription_id = _check_id(subscription_id, "subscription_id")
        if as_of is not None:
            as_of = _check_date(as_of, "as_of")
        sub = self.store.get_subscription(subscription_id)
        paid = self._paid_cents(subscription_id, as_of=as_of)
        return {
            "subscription_id": sub.id,
            "member_id": sub.member_id,
            "plan_id": sub.plan_id,
            "status": sub.status,
            "price_cents": sub.price_cents,
            "paid_cents": paid,
            "balance_cents": paid - sub.price_cents,
            "arrears_cents": max(0, sub.price_cents - paid),
        }

    def arrears(self, as_of) -> list:
        """Subscriptions owing money as of a date, largest first.

        Active, frozen and expired subscriptions that started on or
        before ``as_of`` with arrears > 0.  The full price is due at
        ``start_on`` (no installment schedule in v1) and only
        payments with ``paid_on <= as_of`` count.
        """
        as_of = _check_date(as_of, "as_of")
        rows = []
        for sub in self.store.list_subscriptions():
            if sub.status not in _ARREARS_SUB_STATUSES:
                continue
            if sub.start_on > as_of:
                continue
            paid = self._paid_cents(sub.id, as_of=as_of)
            owing = sub.price_cents - paid
            if owing <= 0:
                continue
            member = self.store.get_member(sub.member_id)
            plan = self.store.get_plan(sub.plan_id)
            rows.append({
                "subscription_id": sub.id,
                "member_id": sub.member_id,
                "member_name": member.name,
                "plan_id": sub.plan_id,
                "plan_name": plan.name,
                "status": sub.status,
                "start_on": sub.start_on,
                "end_on": sub.end_on,
                "price_cents": sub.price_cents,
                "paid_cents": paid,
                "balance_cents": paid - sub.price_cents,
                "arrears_cents": owing,
            })
        rows.sort(key=lambda r: (-r["arrears_cents"], r["subscription_id"]))
        return rows

    # ------------------------------------------------------------------
    # Retention / schedule queries
    # ------------------------------------------------------------------

    def expiring(self, as_of, within_days=30) -> list:
        """Active subscriptions ending in [as_of, as_of+within_days]."""
        as_of = _check_date(as_of, "as_of")
        within_days = _check_int_range(
            within_days, "within_days", 0, _MAX_WITHIN_DAYS
        )
        # Clamped: as_of=2100-12-31 with within_days=3650 must
        # return the window ending at the supported-range edge,
        # not raise from add_days bounds.
        horizon = _add_days_clamped(as_of, within_days)
        rows = []
        for sub in self.store.list_subscriptions(status="active"):
            if not (as_of <= sub.end_on <= horizon):
                continue
            member = self.store.get_member(sub.member_id)
            plan = self.store.get_plan(sub.plan_id)
            rows.append({
                "subscription_id": sub.id,
                "member_id": sub.member_id,
                "member_name": member.name,
                "plan_id": sub.plan_id,
                "plan_name": plan.name,
                "status": sub.status,
                "start_on": sub.start_on,
                "end_on": sub.end_on,
                "days_left": days_between(as_of, sub.end_on),
                "price_cents": sub.price_cents,
            })
        rows.sort(key=lambda r: (r["end_on"], r["subscription_id"]))
        return rows

    def class_utilization(self, session_on=None) -> list:
        """Per-session booking counts and fill percentage.

        ``fill_pct`` is ``100 * (booked + attended) / capacity``
        rounded to one decimal.  Sorted by date, then start time.
        """
        if session_on is not None:
            session_on = _check_date(session_on, "session_on")
        rows = []
        for session in self.store.list_sessions(session_on=session_on):
            counts = {"booked": 0, "waitlisted": 0,
                      "attended": 0, "no_show": 0}
            for booking in self.store.list_bookings(
                session_id=session.id
            ):
                if booking.status in counts:
                    counts[booking.status] += 1
            filled = counts["booked"] + counts["attended"]
            rows.append({
                "session_id": session.id,
                "trainer_id": session.trainer_id,
                "title": session.title,
                "session_on": session.session_on,
                "start_time": session.start_time,
                "duration_min": session.duration_min,
                "room": session.room,
                "capacity": session.capacity,
                "booked": counts["booked"],
                "waitlisted": counts["waitlisted"],
                "attended": counts["attended"],
                "no_show": counts["no_show"],
                "fill_pct": round(100.0 * filled / session.capacity, 1),
            })
        rows.sort(key=lambda r: (r["session_on"], r["start_time"],
                                 r["session_id"]))
        return rows

    def inactive_members(self, as_of, days=30) -> list:
        """Paying members who have stopped showing up (retention list).

        Active members with an active subscription covering ``as_of``
        but no check-in in ``[as_of - days + 1, as_of]``.  Sorted by
        member name.
        """
        as_of = _check_date(as_of, "as_of")
        days = _check_int_range(days, "days", 1, _MAX_INACTIVE_DAYS)
        # Clamped: as_of=2000-01-01 with a long look-back starts
        # the window at the supported-range edge.
        window_start = _add_days_clamped(as_of, -(days - 1))
        rows = []
        for member in self.store.list_members(status="active"):
            sub = self._active_covering(member.id, as_of)
            if sub is None:
                continue
            history = [
                entry.checked_on
                for entry in self.store.list_checkins(member_id=member.id)
                if entry.checked_on <= as_of
            ]
            if any(window_start <= day <= as_of for day in history):
                continue
            last = max(history) if history else None
            plan = self.store.get_plan(sub.plan_id)
            rows.append({
                "member_id": member.id,
                "member_name": member.name,
                "name": member.name,
                "subscription_id": sub.id,
                "plan_id": sub.plan_id,
                "plan_name": plan.name,
                "end_on": sub.end_on,
                "last_checkin_on": last,
                "last_check_in_on": last,
                "days_since_last_checkin": (
                    days_between(last, as_of) if last else None
                ),
            })
        rows.sort(key=lambda r: (r["member_name"].lower(),
                                 r["member_id"]))
        return rows

    def revenue(self, start_period, end_period) -> dict:
        """Collected payments and contracted subscriptions by period.

        Payments count in the period they were paid; subscriptions
        count in the period they started, at their price snapshot
        (including subscriptions cancelled later).
        """
        start_period = _check_period(start_period, "start_period")
        end_period = _check_period(end_period, "end_period")
        if start_period > end_period:
            raise ValidationError(
                f"start_period {start_period} is after "
                f"end_period {end_period}"
            )
        by_period = {
            period: {
                "period": period,
                "collected_cents": 0,
                "payment_count": 0,
                "subscriptions_started": 0,
                "contracted_cents": 0,
            }
            for period in iter_periods(start_period, end_period)
        }
        for payment in self.store.list_payments():
            bucket = by_period.get(period_of(payment.paid_on))
            if bucket is not None:
                bucket["collected_cents"] += payment.amount_cents
                bucket["payment_count"] += 1
        for sub in self.store.list_subscriptions():
            bucket = by_period.get(period_of(sub.start_on))
            if bucket is not None:
                bucket["subscriptions_started"] += 1
                bucket["contracted_cents"] += sub.price_cents
        periods = [by_period[p] for p in sorted(by_period)]
        return {
            "start_period": start_period,
            "end_period": end_period,
            "collected_cents": sum(p["collected_cents"] for p in periods),
            "payment_count": sum(p["payment_count"] for p in periods),
            "subscriptions_started": sum(
                p["subscriptions_started"] for p in periods
            ),
            "contracted_cents": sum(
                p["contracted_cents"] for p in periods
            ),
            "by_period": periods,
        }

    def dashboard(self, as_of) -> dict:
        """Headline numbers for one date."""
        as_of = _check_date(as_of, "as_of")
        counts = self.store.counts()
        arrears_rows = self.arrears(as_of)
        week_start = _add_days_clamped(as_of, -6)
        checkins_7d = sum(
            1 for entry in self.store.list_checkins()
            if week_start <= entry.checked_on <= as_of
        )
        sessions_today = self.store.list_sessions(session_on=as_of)
        active_subs = len(self.store.list_subscriptions(status="active"))
        frozen_subs = len(self.store.list_subscriptions(status="frozen"))
        expiring_30d = len(self.expiring(as_of, within_days=30))
        arrears_total = sum(r["arrears_cents"] for r in arrears_rows)
        waitlisted = len(
            self.store.list_bookings(status="waitlisted")
        )
        return {
            "as_of": as_of,
            "counts": counts,
            "active_subscriptions": active_subs,
            "frozen_subscriptions": frozen_subs,
            "frozen_count": frozen_subs,
            "expiring_in_30_days": expiring_30d,
            "expiring_30d_count": expiring_30d,
            "arrears_total_cents": arrears_total,
            "arrears_count": len(arrears_rows),
            "checkins_last_7_days": checkins_7d,
            "checkins_7d_count": checkins_7d,
            "sessions_on_as_of": len(sessions_today),
            "sessions_today_count": len(sessions_today),
            "session_ids_on_as_of": [s.id for s in sessions_today],
            "waitlisted_count": waitlisted,
        }

    # ------------------------------------------------------------------
    # Demo data
    # ------------------------------------------------------------------

    def seed_demo(self) -> dict:
        """Seed fictional DEMO data (fixed 2026 dates, deterministic).

        Refuses to run when any member already exists, so demo data
        can never be mixed into a real database by accident.  The
        whole seed is one transaction: a failure leaves nothing
        behind.  Reference date for the story the data tells is
        2026-06-15: one member is in arrears, one subscription
        expires within days, one is frozen, and one class is full
        with a waitlist.
        """
        with self.store.transaction():
            if self.store.list_members():
                raise StateError(
                    "demo data can only be seeded into an empty "
                    "database (members already exist)"
                )
            monthly = self.create_plan(
                "DEMO Monthly", duration_days=30, price_cents=19900,
                max_checkins=0,
            )
            quarterly = self.create_plan(
                "DEMO Quarterly", duration_days=90, price_cents=49900,
                max_checkins=0,
            )
            starter = self.create_plan(
                "DEMO Starter 10 visits", duration_days=60,
                price_cents=14900, max_checkins=10,
            )
            yoga = self.create_trainer("DEMO Trainer One",
                                       specialty="Yoga")
            strength = self.create_trainer("DEMO Trainer Two",
                                           specialty="Strength")
            members = []
            for index in range(1, 7):
                members.append(self.create_member(
                    f"DEMO Member {index}",
                    email=f"demo.member{index}@example.com",
                    phone="",
                    joined_on="2026-01-05",
                ))
            m1, m2, m3, m4, m5, m6 = members

            # Paid in full, ends 2026-06-30.
            sub1 = self.create_subscription(m1.id, monthly.id,
                                            "2026-06-01")
            self.record_payment(sub1.id, 19900, "2026-06-01",
                                method="card", reference="DEMO")
            # In arrears: 5000 of 19900 paid, 14900 owing.
            sub2 = self.create_subscription(m2.id, monthly.id,
                                            "2026-06-01")
            self.record_payment(sub2.id, 5000, "2026-06-02",
                                method="card", reference="DEMO")
            # Expiring soon: 2026-05-20 + 30 days - 1 = 2026-06-18.
            sub3 = self.create_subscription(m3.id, monthly.id,
                                            "2026-05-20")
            self.record_payment(sub3.id, 19900, "2026-05-20",
                                method="bank", reference="DEMO")
            # Frozen for 14 days: end moves 2026-06-30 -> 2026-07-14.
            sub4 = self.create_subscription(m4.id, monthly.id,
                                            "2026-06-01")
            self.record_payment(sub4.id, 19900, "2026-06-01",
                                method="card", reference="DEMO")
            self.freeze_subscription(sub4.id, 14)
            # Starter plan with a 10-visit allowance.
            sub5 = self.create_subscription(m5.id, starter.id,
                                            "2026-06-01")
            self.record_payment(sub5.id, 14900, "2026-06-01",
                                method="cash", reference="DEMO")
            # Paid in full but never checks in (retention example).
            sub6 = self.create_subscription(m6.id, monthly.id,
                                            "2026-06-01")
            self.record_payment(sub6.id, 19900, "2026-06-01",
                                method="card", reference="DEMO")
            # Quarterly plan exists in the catalogue even though no
            # demo member is on it yet.
            _ = quarterly

            # Full class (capacity 2) with one waitlisted member.
            full = self.create_session(
                yoga.id, "DEMO Sunrise Yoga", "2026-06-16", "07:00",
                duration_min=60, capacity=2, room="Studio A",
            )
            self.book_class(full.id, m1.id)
            self.book_class(full.id, m2.id)
            self.book_class(full.id, m5.id)  # waitlisted
            evening = self.create_session(
                strength.id, "DEMO Strength Basics", "2026-06-16",
                "18:00", duration_min=45, capacity=10, room="Studio B",
            )
            self.book_class(evening.id, m1.id)
            self.book_class(evening.id, m3.id)
            morning = self.create_session(
                yoga.id, "DEMO Morning Yoga", "2026-06-17", "07:00",
                duration_min=60, capacity=10, room="Studio A",
            )
            self.book_class(morning.id, m2.id)
            lunch = self.create_session(
                strength.id, "DEMO Lunch Strength", "2026-06-18",
                "12:00", duration_min=45, capacity=10, room="Studio B",
            )
            self.book_class(lunch.id, m6.id)

            for member, days in (
                (m1, ("2026-06-10", "2026-06-11", "2026-06-12")),
                (m2, ("2026-06-10",)),
                (m3, ("2026-06-09",)),
                (m5, ("2026-06-10", "2026-06-12")),
            ):
                for day in days:
                    self.check_in(member.id, day, method="card")

            counts = self.store.counts()
            return {
                "seeded": True,
                "plans": 3,
                "trainers": 2,
                "members": 6,
                "subscriptions": 6,
                "sessions": 4,
                "bookings": 7,
                "checkins": 7,
                "payments": 6,
                "counts": counts,
            }
