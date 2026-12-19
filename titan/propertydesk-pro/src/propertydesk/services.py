"""Business rules for PropertyDesk Pro.

:class:`PropertyService` wraps a :class:`~propertydesk.store.Store` and
holds every rule that spans more than one record:

- lease creation/activation with inclusive date-overlap protection per
  unit, tenant/property/unit status checks, and unit occupancy sync,
- rent schedules (full month charged for partial first/last months --
  a documented decision, no proration), balances and arrears,
- lease expiry windows, vacancy and contracted-rent aggregates,
- maintenance status transitions (``open -> in_progress -> resolved
  -> closed``, plus ``open -> resolved``; ``closed`` is terminal),
- expense recording with unit/property consistency,
- per-property profit and loss, a dashboard aggregate, and
  deterministic fictional demo seeding.

Conventions (shared with :mod:`propertydesk.domain`): money is integer
cents, dates are ISO ``YYYY-MM-DD`` strings, periods are ``YYYY-MM``
strings.  All failures raise the typed errors from
:mod:`propertydesk.errors`; booleans are never accepted as integers.

Only the Python standard library is used.
"""

from __future__ import annotations

import contextlib
from datetime import date as _date
from datetime import timedelta

from .domain import (
    days_between,
    iter_periods,
    period_of,
    safe_repr,
    validate_cents,
    validate_choice,
    validate_date,
    validate_id,
    validate_period,
    validate_text,
)
from .errors import ConflictError, StateError, ValidationError

__all__ = ["PropertyService", "DEMO_AS_OF"]

#: Fixed "as of" date the demo seed is calibrated against: exactly one
#: demo lease is in arrears on this date, so tests are deterministic.
DEMO_AS_OF = "2026-04-15"

_PAYMENT_METHODS = ("bank", "cash", "card", "cheque", "other")
_EXPENSE_CATEGORIES = (
    "tax", "insurance", "utilities", "repairs", "management",
    "mortgage", "other",
)
_PRIORITIES = ("low", "normal", "high", "urgent")
_PRIORITY_RANK = {"urgent": 0, "high": 1, "normal": 2, "low": 3}

#: Allowed maintenance transitions; ``closed`` is terminal.
_MAINTENANCE_TRANSITIONS = {
    "open": {"in_progress", "resolved"},
    "in_progress": {"resolved"},
    "resolved": {"closed"},
    "closed": set(),
}


# ---------------------------------------------------------------------------
# Small validation helpers (strict types: bool is not an int)
# ---------------------------------------------------------------------------

def _repr(value) -> str:
    """Short, safe repr for error messages.

    Delegates to :func:`propertydesk.domain.safe_repr`, which
    describes a huge int by size instead of calling ``repr`` on it
    (that would raise ``ValueError`` past Python's int-to-string
    limit) and escapes lone surrogates so messages stay encodable.
    """
    return safe_repr(value)


def _check_id(value, field: str) -> int:
    if type(value) is not int:
        raise ValidationError(
            f"{field} must be a positive integer, got {_repr(value)}"
        )
    return validate_id(value, field)


def _check_optional_id(value, field: str):
    if value is None:
        return None
    return _check_id(value, field)


def _check_bool(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be a boolean, got {_repr(value)}")
    return value


def _check_int_range(value, field: str, low: int, high: int) -> int:
    if type(value) is not int or value < low or value > high:
        raise ValidationError(
            f"{field} must be an integer between {low} and {high}, "
            f"got {_repr(value)}"
        )
    return value


def _check_cents(value, field: str, *, allow_zero: bool = True) -> int:
    if type(value) is not int:
        raise ValidationError(
            f"{field} must be integer cents, got {_repr(value)}"
        )
    return validate_cents(value, field, allow_zero=allow_zero)


def _check_date(value, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be an ISO date string, got {_repr(value)}"
        )
    return validate_date(value, field)


def _check_period(value, field: str = "period") -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a YYYY-MM period string, got {_repr(value)}"
        )
    return validate_period(value, field)


def _check_text(value, field: str, max_len: int = 200,
                required: bool = True) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {_repr(value)}")
    return validate_text(value, field, max_len=max_len, required=required)


def _today() -> str:
    return _date.today().isoformat()


def _overlaps(a_start: str, a_end: str, b_start: str, b_end: str) -> bool:
    """Inclusive overlap of two ISO date ranges (lexicographic = chrono)."""
    return a_start <= b_end and b_start <= a_end


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class PropertyService:
    """Lease, payment, maintenance, expense and reporting rules."""

    def __init__(self, store) -> None:
        if store is None:
            raise ValidationError("store is required")
        self.store = store

    def _transaction(self):
        """Atomic block over the store, when the store provides one.

        Check-then-write rules (lease overlap, maintenance
        transitions, demo seeding) run inside the store's
        ``BEGIN IMMEDIATE`` transaction so they are atomic against
        other connections/processes, not just this process.  A
        store-like object without ``transaction()`` (an embedder's
        test double) degrades to no wrapping rather than failing.
        """
        transaction = getattr(self.store, "transaction", None)
        if callable(transaction):
            return transaction()
        return contextlib.nullcontext()

    # -- thin validated passthroughs --------------------------------------

    def create_property(self, name, address, city, kind, created_on=None):
        """Create a property (field validation lives in domain/store).

        ``created_on`` defaults to today when omitted.
        """
        if created_on is None:
            created_on = _today()
        _check_date(created_on, "created_on")
        return self.store.add_property(name, address, city, kind, created_on)

    def create_unit(self, property_id, label, bedrooms=0, bathrooms=0,
                    area_sqm=0, monthly_rent_cents=0, status="vacant"):
        """Create a unit under an existing property."""
        _check_id(property_id, "property_id")
        _check_cents(monthly_rent_cents, "monthly_rent_cents")
        with self._transaction():
            return self.store.add_unit(
                property_id, label, bedrooms, bathrooms, area_sqm,
                monthly_rent_cents, status=status,
            )

    def create_tenant(self, name, email="", phone=""):
        """Create a tenant (field validation lives in domain/store)."""
        return self.store.add_tenant(name, email=email, phone=phone)

    # -- leases -------------------------------------------------------------

    def _check_lease_parties(self, unit_id, tenant_id):
        """Fetch unit/tenant/property, enforcing existence + active flags.

        Returns ``(unit, tenant, property)``.  Missing rows raise
        :class:`~propertydesk.errors.NotFoundError` from the store;
        archived tenant/property raise :class:`StateError`.
        """
        unit = self.store.get_unit(unit_id)
        tenant = self.store.get_tenant(tenant_id)
        prop = self.store.get_property(unit.property_id)
        if tenant.status != "active":
            raise StateError(
                f"tenant {tenant_id} is {tenant.status}, not active"
            )
        if prop.status != "active":
            raise StateError(
                f"property {prop.id} is {prop.status}, not active"
            )
        return unit, tenant, prop

    def _check_activation(self, unit, start_on, end_on, exclude_lease_id=None):
        """Unit-status and inclusive-overlap checks for activation."""
        if unit.status == "maintenance":
            raise StateError(
                f"unit {unit.id} is in maintenance and cannot be leased"
            )
        for other in self.store.list_leases(unit_id=unit.id, status="active"):
            if exclude_lease_id is not None and other.id == exclude_lease_id:
                continue
            if _overlaps(start_on, end_on, other.start_on, other.end_on):
                raise ConflictError(
                    f"unit {unit.id} already has active lease {other.id} "
                    f"overlapping {start_on}..{end_on} "
                    f"({other.start_on}..{other.end_on})"
                )

    def create_lease(self, unit_id, tenant_id, start_on, end_on,
                     monthly_rent_cents, deposit_cents=0, rent_due_day=1,
                     activate=True):
        """Create a lease, activating it by default.

        Unit and tenant must exist, the tenant and the unit's property
        must be active.  When activating, no other *active* lease on
        the same unit may overlap ``[start_on, end_on]`` inclusive
        (:class:`ConflictError`), the unit must not be in maintenance,
        and the unit becomes ``occupied``.  Draft leases
        (``activate=False``) skip the overlap and unit-status checks
        and leave the unit status untouched.
        """
        _check_id(unit_id, "unit_id")
        _check_id(tenant_id, "tenant_id")
        start_on = _check_date(start_on, "start_on")
        end_on = _check_date(end_on, "end_on")
        if end_on < start_on:
            raise ValidationError(
                f"end_on {end_on} is before start_on {start_on}"
            )
        _check_cents(monthly_rent_cents, "monthly_rent_cents",
                     allow_zero=False)
        _check_cents(deposit_cents, "deposit_cents")
        _check_int_range(rent_due_day, "rent_due_day", 1, 28)
        _check_bool(activate, "activate")
        # The overlap check, the insert, and the unit-status update
        # are one BEGIN IMMEDIATE transaction: a concurrent writer on
        # another connection cannot slip a second active lease in
        # between the check and the insert (double-letting), and a
        # failure part-way leaves no lease and no status change.
        with self._transaction():
            unit, _tenant, _prop = self._check_lease_parties(
                unit_id, tenant_id
            )
            if activate:
                self._check_activation(unit, start_on, end_on)
            lease = self.store.add_lease(
                unit_id, tenant_id, start_on, end_on, monthly_rent_cents,
                deposit_cents=deposit_cents, rent_due_day=rent_due_day,
                status="active" if activate else "draft",
            )
            if activate and unit.status != "occupied":
                self.store.set_unit_status(unit.id, "occupied")
            return lease

    def activate_lease(self, lease_id):
        """Move a draft lease to active, with the creation checks."""
        _check_id(lease_id, "lease_id")
        # Status read, overlap check, activation, and unit-status
        # update are atomic (see create_lease): two concurrent
        # activations of overlapping drafts on one unit produce
        # exactly one active lease.
        with self._transaction():
            lease = self.store.get_lease(lease_id)
            if lease.status != "draft":
                raise StateError(
                    f"lease {lease_id} is {lease.status}, only a draft "
                    "lease can be activated"
                )
            unit, _tenant, _prop = self._check_lease_parties(
                lease.unit_id, lease.tenant_id
            )
            self._check_activation(
                unit, lease.start_on, lease.end_on,
                exclude_lease_id=lease.id,
            )
            self.store.set_lease_status(lease_id, "active")
            if unit.status != "occupied":
                self.store.set_unit_status(unit.id, "occupied")
            return self.store.get_lease(lease_id)

    def end_lease(self, lease_id, terminated=False):
        """End (or terminate) an active/draft lease.

        If an *active* lease ends and no other active lease remains
        on the unit, the unit becomes ``vacant`` -- unless it is in
        ``maintenance``, which is kept.  Ending a *draft* lease never
        touches the unit status: a draft never occupied the unit, so
        freeing it could wrongly vacate a unit another lease holds.
        Ending an already ended/terminated lease raises
        :class:`StateError`.
        """
        _check_id(lease_id, "lease_id")
        _check_bool(terminated, "terminated")
        with self._transaction():
            lease = self.store.get_lease(lease_id)
            if lease.status not in ("active", "draft"):
                raise StateError(
                    f"lease {lease_id} is already {lease.status}"
                )
            was_active = lease.status == "active"
            new_status = "terminated" if terminated else "ended"
            self.store.set_lease_status(lease_id, new_status)
            if was_active:
                remaining = [
                    other for other in self.store.list_leases(
                        unit_id=lease.unit_id, status="active"
                    )
                    if other.id != lease_id
                ]
                if not remaining:
                    unit = self.store.get_unit(lease.unit_id)
                    if unit.status == "occupied":
                        self.store.set_unit_status(unit.id, "vacant")
            return self.store.get_lease(lease_id)

    # -- payments, schedule, balance, arrears ------------------------------

    def record_payment(self, lease_id, amount_cents, paid_on, period=None,
                       method="bank", reference=""):
        """Record a rent payment against a non-draft lease.

        ``period`` defaults to the period of ``paid_on`` and must lie
        within the lease's start..end periods.  Overpayment is allowed
        and shows up as a credit (positive) balance.
        """
        _check_id(lease_id, "lease_id")
        _check_cents(amount_cents, "amount_cents", allow_zero=False)
        paid_on = _check_date(paid_on, "paid_on")
        if period is None:
            period = period_of(paid_on)
        period = _check_period(period)
        method = validate_choice(method, "method", _PAYMENT_METHODS)
        reference = _check_text(reference, "reference", required=False)
        with self._transaction():
            lease = self.store.get_lease(lease_id)
            if lease.status == "draft":
                raise StateError(
                    f"lease {lease_id} is a draft; activate it before "
                    "recording payments"
                )
            first, last = period_of(lease.start_on), period_of(lease.end_on)
            if period < first or period > last:
                raise ValidationError(
                    f"period {period} is outside lease {lease_id} periods "
                    f"{first}..{last}"
                )
            return self.store.add_payment(
                lease_id, amount_cents, paid_on, period,
                method=method, reference=reference,
            )

    def rent_schedule(self, lease_id) -> list:
        """One row per period from start period to end period.

        Each row is ``{period, due_on, amount_cents}`` where ``due_on``
        is ``rent_due_day`` in that month (<= 28, so always a real
        date), clamped into the lease term ``[start_on, end_on]``: a
        charge is never due before the lease starts or after it ends
        (a lease starting on the 20th with due day 1 has its first
        charge due on the 20th, not the 1st).  Partial first/last
        months are still charged in full -- no proration (documented
        decision) -- and an ended/terminated lease keeps accruing
        charges up to its contractual ``end_on``, so end a lease at
        the tenant's actual departure.
        """
        _check_id(lease_id, "lease_id")
        lease = self.store.get_lease(lease_id)
        rows = []
        for period in iter_periods(
            period_of(lease.start_on), period_of(lease.end_on)
        ):
            due_on = f"{period}-{lease.rent_due_day:02d}"
            due_on = max(lease.start_on, min(lease.end_on, due_on))
            rows.append({
                "period": period,
                "due_on": due_on,
                "amount_cents": lease.monthly_rent_cents,
            })
        return rows

    def lease_balance(self, lease_id, as_of) -> dict:
        """Expected vs paid for a lease as of a date.

        ``expected_cents`` sums schedule rows with ``due_on <= as_of``;
        ``paid_cents`` sums payments with ``paid_on <= as_of``;
        ``balance_cents = paid - expected`` (positive = credit);
        ``arrears_cents = max(0, expected - paid)``.
        """
        _check_id(lease_id, "lease_id")
        as_of = _check_date(as_of, "as_of")
        lease = self.store.get_lease(lease_id)
        due_rows = [
            row for row in self.rent_schedule(lease_id)
            if row["due_on"] <= as_of
        ]
        expected = sum(row["amount_cents"] for row in due_rows)
        paid = sum(
            payment.amount_cents
            for payment in self.store.list_payments(lease_id=lease_id)
            if payment.paid_on <= as_of
        )
        return {
            "lease_id": lease_id,
            "unit_id": lease.unit_id,
            "tenant_id": lease.tenant_id,
            "status": lease.status,
            "as_of": as_of,
            "expected_cents": expected,
            "paid_cents": paid,
            "balance_cents": paid - expected,
            "arrears_cents": max(0, expected - paid),
            "periods_due": len(due_rows),
        }

    def arrears(self, as_of) -> list:
        """Leases (active/ended/terminated) with arrears > 0 as of a date.

        Sorted by arrears descending, then lease id.  Each row carries
        the unit label and tenant name for display.
        """
        as_of = _check_date(as_of, "as_of")
        units = {unit.id: unit for unit in self.store.list_units()}
        tenants = {t.id: t for t in self.store.list_tenants()}
        rows = []
        for lease in self.store.list_leases():
            if lease.status not in ("active", "ended", "terminated"):
                continue
            balance = self.lease_balance(lease.id, as_of)
            if balance["arrears_cents"] <= 0:
                continue
            unit = units.get(lease.unit_id)
            tenant = tenants.get(lease.tenant_id)
            rows.append({
                "lease_id": lease.id,
                "unit_id": lease.unit_id,
                "unit_label": unit.label if unit else "",
                "property_id": unit.property_id if unit else None,
                "tenant_id": lease.tenant_id,
                "tenant_name": tenant.name if tenant else "",
                "status": lease.status,
                "start_on": lease.start_on,
                "end_on": lease.end_on,
                "monthly_rent_cents": lease.monthly_rent_cents,
                "expected_cents": balance["expected_cents"],
                "paid_cents": balance["paid_cents"],
                "balance_cents": balance["balance_cents"],
                "arrears_cents": balance["arrears_cents"],
                "periods_due": balance["periods_due"],
                "as_of": as_of,
            })
        rows.sort(key=lambda row: (-row["arrears_cents"], row["lease_id"]))
        return rows

    def expiring_leases(self, as_of, within_days=60) -> list:
        """Active leases ending in ``[as_of, as_of + within_days]``.

        Sorted by end date, then lease id.
        """
        as_of = _check_date(as_of, "as_of")
        _check_int_range(within_days, "within_days", 0, 3650)
        horizon = (
            _date.fromisoformat(as_of) + timedelta(days=within_days)
        ).isoformat()
        units = {unit.id: unit for unit in self.store.list_units()}
        tenants = {t.id: t for t in self.store.list_tenants()}
        rows = []
        for lease in self.store.list_leases(status="active"):
            if not (as_of <= lease.end_on <= horizon):
                continue
            unit = units.get(lease.unit_id)
            tenant = tenants.get(lease.tenant_id)
            rows.append({
                "lease_id": lease.id,
                "unit_id": lease.unit_id,
                "unit_label": unit.label if unit else "",
                "property_id": unit.property_id if unit else None,
                "tenant_id": lease.tenant_id,
                "tenant_name": tenant.name if tenant else "",
                "status": lease.status,
                "start_on": lease.start_on,
                "end_on": lease.end_on,
                "days_left": days_between(as_of, lease.end_on),
                "monthly_rent_cents": lease.monthly_rent_cents,
                "deposit_cents": lease.deposit_cents,
            })
        rows.sort(key=lambda row: (row["end_on"], row["lease_id"]))
        return rows

    # -- vacancy / dashboard -------------------------------------------------

    def vacancy(self) -> dict:
        """Unit occupancy counts and rent potential vs contracted rent.

        Counts are by the unit's stored ``status`` (vacant /
        occupied / maintenance), which lease activation and ending
        keep in sync; contracted rent sums active leases.  A unit
        manually set ``occupied`` with no active lease (or the
        reverse) therefore shows in the status counts as set -- the
        status is the operator-visible occupancy record.
        """
        units = self.store.list_units()
        vacant = sum(1 for u in units if u.status == "vacant")
        occupied = sum(1 for u in units if u.status == "occupied")
        maintenance = sum(1 for u in units if u.status == "maintenance")
        total = len(units)
        rate = round(100.0 * vacant / total, 1) if total else 0.0
        contracted = sum(
            lease.monthly_rent_cents
            for lease in self.store.list_leases(status="active")
        )
        return {
            "total_units": total,
            "vacant_units": vacant,
            "occupied_units": occupied,
            "maintenance_units": maintenance,
            # Short aliases for display layers.
            "total": total,
            "vacant": vacant,
            "occupied": occupied,
            "maintenance": maintenance,
            "vacancy_rate_pct": rate,
            "potential_monthly_rent_cents": sum(
                u.monthly_rent_cents for u in units
            ),
            "contracted_monthly_rent_cents": contracted,
        }

    def dashboard(self, as_of) -> dict:
        """Headline aggregates as of a date (arrears, expiry, upkeep)."""
        as_of = _check_date(as_of, "as_of")
        arrears_rows = self.arrears(as_of)
        open_requests = self.open_maintenance()
        vacancy = self.vacancy()
        deposits = sum(
            lease.deposit_cents
            for lease in self.store.list_leases(status="active")
        )
        arrears_total = sum(row["arrears_cents"] for row in arrears_rows)
        return {
            "as_of": as_of,
            "counts": self.store.counts(),
            "vacancy": vacancy,
            "arrears_total_cents": arrears_total,
            "total_arrears_cents": arrears_total,
            "arrears_count": len(arrears_rows),
            "expiring_count": len(self.expiring_leases(as_of, 60)),
            "open_maintenance_count": len(open_requests),
            "urgent_maintenance_count": sum(
                1 for req in open_requests if req.priority == "urgent"
            ),
            "contracted_monthly_rent_cents":
                vacancy["contracted_monthly_rent_cents"],
            "deposits_held_cents": deposits,
        }

    # -- maintenance ---------------------------------------------------------

    def report_maintenance(self, unit_id, title, description="",
                           priority="normal", reported_on=None, vendor=""):
        """Open a maintenance request for an existing unit."""
        _check_id(unit_id, "unit_id")
        title = _check_text(title, "title")
        description = _check_text(
            description, "description", max_len=1000, required=False
        )
        priority = validate_choice(priority, "priority", _PRIORITIES)
        if reported_on is None:
            reported_on = _today()
        reported_on = _check_date(reported_on, "reported_on")
        vendor = _check_text(vendor, "vendor", required=False)
        with self._transaction():
            self.store.get_unit(unit_id)  # NotFoundError if absent
            return self.store.add_maintenance(
                unit_id, title, description=description,
                priority=priority, reported_on=reported_on, vendor=vendor,
            )

    def open_maintenance(self) -> list:
        """Open + in-progress requests, urgent first, then oldest."""
        requests = [
            req for req in self.store.list_maintenance()
            if req.status in ("open", "in_progress")
        ]
        requests.sort(
            key=lambda req: (
                _PRIORITY_RANK.get(req.priority, len(_PRIORITY_RANK)),
                req.reported_on,
                req.id,
            )
        )
        return requests

    def transition_maintenance(self, request_id, status, resolved_on=None,
                               cost_cents=None, vendor=None):
        """Move a maintenance request along its allowed transitions.

        ``open -> in_progress -> resolved -> closed`` plus
        ``open -> resolved``; ``closed`` is terminal.  Resolving
        requires ``resolved_on`` (>= reported_on); ``cost_cents`` and
        ``vendor`` may be set when resolving/closing.
        """
        _check_id(request_id, "request_id")
        status = validate_choice(
            status, "status",
            ("open", "in_progress", "resolved", "closed"),
        )
        # Read-check-update is one transaction, so two concurrent
        # transitions cannot both validate against the same stale
        # status (for example both resolving, or a close racing a
        # resolve and resurrecting a closed request).
        with self._transaction():
            request = self.store.get_maintenance(request_id)
            allowed = _MAINTENANCE_TRANSITIONS.get(request.status, set())
            if status not in allowed:
                raise StateError(
                    f"maintenance request {request_id} is "
                    f"{request.status}; cannot move to {status}"
                )
            updates = {"status": status}
            if status == "resolved":
                if resolved_on is None:
                    raise ValidationError(
                        "resolved_on is required when resolving a "
                        "maintenance request"
                    )
                resolved_on = _check_date(resolved_on, "resolved_on")
                if resolved_on < request.reported_on:
                    raise ValidationError(
                        f"resolved_on {resolved_on} is before "
                        f"reported_on {request.reported_on}"
                    )
                updates["resolved_on"] = resolved_on
            elif resolved_on is not None:
                raise ValidationError(
                    "resolved_on may only be set when resolving"
                )
            if cost_cents is not None:
                updates["cost_cents"] = _check_cents(
                    cost_cents, "cost_cents"
                )
            if vendor is not None:
                updates["vendor"] = _check_text(
                    vendor, "vendor", required=False
                )
            return self.store.update_maintenance(request_id, **updates)

    def start_maintenance(self, request_id):
        """Move an open request to in_progress."""
        return self.transition_maintenance(request_id, "in_progress")

    def resolve_maintenance(self, request_id, resolved_on, cost_cents=0,
                            vendor=None):
        """Resolve an open/in-progress request with date and cost."""
        return self.transition_maintenance(
            request_id, "resolved", resolved_on=resolved_on,
            cost_cents=cost_cents, vendor=vendor,
        )

    def close_maintenance(self, request_id, cost_cents=None, vendor=None):
        """Close a resolved request (terminal)."""
        return self.transition_maintenance(
            request_id, "closed", cost_cents=cost_cents, vendor=vendor
        )

    # -- expenses and P&L ----------------------------------------------------

    def record_expense(self, property_id, category, amount_cents,
                       incurred_on, unit_id=None, vendor="", note=""):
        """Record an expense; a given unit must belong to the property."""
        _check_id(property_id, "property_id")
        category = validate_choice(category, "category", _EXPENSE_CATEGORIES)
        _check_cents(amount_cents, "amount_cents", allow_zero=False)
        incurred_on = _check_date(incurred_on, "incurred_on")
        unit_id = _check_optional_id(unit_id, "unit_id")
        vendor = _check_text(vendor, "vendor", required=False)
        note = _check_text(note, "note", max_len=1000, required=False)
        with self._transaction():
            self.store.get_property(property_id)  # NotFoundError
            if unit_id is not None:
                unit = self.store.get_unit(unit_id)
                if unit.property_id != property_id:
                    raise ValidationError(
                        f"unit {unit_id} belongs to property "
                        f"{unit.property_id}, not property {property_id}"
                    )
            return self.store.add_expense(
                property_id, category, amount_cents, incurred_on,
                unit_id=unit_id, vendor=vendor, note=note,
            )

    def property_pnl(self, property_id, start_period, end_period) -> dict:
        """Rent collected minus expenses and maintenance for a property.

        Rent counts payments (by payment *period*) on leases of the
        property's units; expenses count by incurred period;
        maintenance counts by ``resolved_on`` period.  All ranges are
        inclusive period ranges.
        """
        _check_id(property_id, "property_id")
        start_period = _check_period(start_period, "start_period")
        end_period = _check_period(end_period, "end_period")
        if end_period < start_period:
            raise ValidationError(
                f"end_period {end_period} is before start_period "
                f"{start_period}"
            )
        self.store.get_property(property_id)  # NotFoundError if absent
        unit_ids = {
            unit.id for unit in self.store.list_units(property_id=property_id)
        }
        lease_ids = {
            lease.id for lease in self.store.list_leases()
            if lease.unit_id in unit_ids
        }
        rent = sum(
            payment.amount_cents
            for payment in self.store.list_payments()
            if payment.lease_id in lease_ids
            and start_period <= payment.period <= end_period
        )
        expenses = sum(
            expense.amount_cents
            for expense in self.store.list_expenses(property_id=property_id)
            if start_period <= period_of(expense.incurred_on) <= end_period
        )
        maintenance = sum(
            req.cost_cents
            for req in self.store.list_maintenance()
            if req.unit_id in unit_ids
            and req.resolved_on
            and start_period <= period_of(req.resolved_on) <= end_period
        )
        return {
            "property_id": property_id,
            "start_period": start_period,
            "end_period": end_period,
            "rent_collected_cents": rent,
            "expenses_cents": expenses,
            "maintenance_cost_cents": maintenance,
            "net_cents": rent - expenses - maintenance,
        }

    # -- demo seed -------------------------------------------------------------

    def seed_demo(self) -> dict:
        """Seed the demo data atomically (see :meth:`_seed_demo`)."""
        with self._transaction():
            return self._seed_demo()

    def _seed_demo(self) -> dict:
        """Seed deterministic fictional DEMO data (2026 dates).

        2 properties, 4 units, 3 tenants, 3 active leases (exactly
        one in arrears as of :data:`DEMO_AS_OF`), payments, 2
        maintenance requests (one open/urgent, one resolved with a
        cost) and 3 expenses.  Raises :class:`StateError` if any
        property already exists, so re-running never duplicates data.
        """
        if self.store.list_properties():
            raise StateError(
                "demo seed refused: properties already exist"
            )
        maple = self.create_property(
            "DEMO Maple Court", "1 DEMO Example Street", "DEMO City",
            "residential", "2026-01-01",
        )
        harbor = self.create_property(
            "DEMO Harbor Offices", "2 DEMO Example Avenue", "DEMO City",
            "commercial", "2026-01-01",
        )
        unit_a1 = self.create_unit(maple.id, "DEMO A1", 2, 1, 70, 120000)
        unit_a2 = self.create_unit(maple.id, "DEMO A2", 1, 1, 50, 100000)
        unit_b1 = self.create_unit(harbor.id, "DEMO B1", 0, 1, 90, 200000)
        unit_b2 = self.create_unit(harbor.id, "DEMO B2", 0, 1, 60, 150000)
        tenant1 = self.create_tenant(
            "DEMO Tenant One", email="demo.one@example.invalid"
        )
        tenant2 = self.create_tenant(
            "DEMO Tenant Two", email="demo.two@example.invalid"
        )
        tenant3 = self.create_tenant(
            "DEMO Tenant Three", email="demo.three@example.invalid"
        )
        # Lease 1: paid Jan-Mar, April rent due 2026-04-01 unpaid, so it
        # is exactly one month in arrears as of DEMO_AS_OF (2026-04-15).
        lease1 = self.create_lease(
            unit_a1.id, tenant1.id, "2026-01-01", "2026-12-31", 120000,
            deposit_cents=240000, rent_due_day=1,
        )
        for month in ("01", "02", "03"):
            self.record_payment(
                lease1.id, 120000, f"2026-{month}-01",
                period=f"2026-{month}", reference="DEMO rent",
            )
        # Lease 2: paid Feb-Apr (due day 5), fully current at DEMO_AS_OF.
        lease2 = self.create_lease(
            unit_a2.id, tenant2.id, "2026-02-01", "2026-12-31", 100000,
            deposit_cents=100000, rent_due_day=5,
        )
        for month in ("02", "03", "04"):
            self.record_payment(
                lease2.id, 100000, f"2026-{month}-05",
                period=f"2026-{month}", reference="DEMO rent",
            )
        # Lease 3: paid Jan-Apr (due day 15; April due on DEMO_AS_OF
        # itself and paid that day), fully current.
        lease3 = self.create_lease(
            unit_b1.id, tenant3.id, "2026-01-15", "2026-11-30", 200000,
            deposit_cents=400000, rent_due_day=15,
        )
        for month in ("01", "02", "03", "04"):
            self.record_payment(
                lease3.id, 200000, f"2026-{month}-15",
                period=f"2026-{month}", reference="DEMO rent",
            )
        urgent = self.report_maintenance(
            unit_a1.id, "DEMO leaking tap",
            description="Fictional demo request.",
            priority="urgent", reported_on="2026-04-10",
        )
        resolved = self.report_maintenance(
            unit_b1.id, "DEMO broken light",
            description="Fictional demo request.",
            priority="normal", reported_on="2026-03-18",
        )
        self.resolve_maintenance(
            resolved.id, "2026-03-20", cost_cents=25000,
            vendor="DEMO Vendor",
        )
        self.record_expense(
            maple.id, "insurance", 60000, "2026-01-10",
            vendor="DEMO Insurer", note="Fictional demo expense.",
        )
        self.record_expense(
            harbor.id, "utilities", 30000, "2026-02-10",
            unit_id=unit_b1.id, vendor="DEMO Utility",
            note="Fictional demo expense.",
        )
        self.record_expense(
            maple.id, "tax", 90000, "2026-03-01",
            note="Fictional demo expense.",
        )
        return {
            "demo_as_of": DEMO_AS_OF,
            "properties": 2,
            "units": 4,
            "tenants": 3,
            "leases": 3,
            "payments": 10,
            "maintenance_requests": 2,
            "expenses": 3,
            "property_ids": [maple.id, harbor.id],
            "unit_ids": [unit_a1.id, unit_a2.id, unit_b1.id, unit_b2.id],
            "tenant_ids": [tenant1.id, tenant2.id, tenant3.id],
            "lease_ids": [lease1.id, lease2.id, lease3.id],
            "maintenance_ids": [urgent.id, resolved.id],
            "counts": self.store.counts(),
        }
