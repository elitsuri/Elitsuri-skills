"""Exception hierarchy for FleetDesk Pro.

All errors raised by the domain, store, and service layers derive from
:class:`FleetDeskError` so callers (CLI, web UI) can catch one base type
and map subclasses to appropriate responses without leaking tracebacks.
"""

__all__ = [
    "FleetDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
    "StateError",
    "AuthError",
]


class FleetDeskError(Exception):
    """Base class for all FleetDesk Pro errors."""


class ValidationError(FleetDeskError):
    """Input failed validation (bad bounds, malformed date, empty name...)."""


class NotFoundError(FleetDeskError):
    """A referenced record does not exist."""


class ConflictError(FleetDeskError):
    """The operation conflicts with existing state (e.g. a duplicate
    licence plate, an overlapping assignment, or the database write
    lock being held by another process)."""


class StateError(FleetDeskError):
    """The operation is not allowed in the record's current state
    (e.g. an odometer reading below the vehicle's current odometer,
    closing an already-closed assignment, using a closed store)."""


class AuthError(FleetDeskError):
    """Authentication or authorization failed."""
