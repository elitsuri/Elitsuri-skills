"""Exception hierarchy for GymDesk Pro.

All errors raised by the domain, store, and service layers derive from
:class:`GymDeskError`, so callers (CLI, web UI, CSV import) can catch one
base type and map subclasses to appropriate responses without leaking
tracebacks or raw ``sqlite3`` errors.

Hierarchy (per the integration contract):

- ``GymDeskError`` -- base class for every domain failure.
- ``ValidationError`` -- input failed validation (bad type, bounds,
  malformed date/period/time/email, empty required text, ...).
- ``NotFoundError`` -- a referenced record does not exist.
- ``StateError`` -- the operation is not allowed in the record's current
  state (e.g. freezing a cancelled subscription, using a closed store).
- ``ConflictError`` -- a subclass of ``StateError`` for operations that
  conflict with existing state (duplicate plan name, overlapping active
  subscription, double booking, database write lock held elsewhere).
"""

__all__ = [
    "GymDeskError",
    "ValidationError",
    "NotFoundError",
    "StateError",
    "ConflictError",
]


class GymDeskError(Exception):
    """Base class for all GymDesk Pro errors."""


class ValidationError(GymDeskError):
    """Input failed validation (bad bounds, malformed date, empty name...)."""


class NotFoundError(GymDeskError):
    """A referenced record does not exist."""


class StateError(GymDeskError):
    """The operation is not allowed in the record's current state."""


class ConflictError(StateError):
    """The operation conflicts with existing state.

    Examples: a duplicate plan name, an overlapping active subscription,
    a second check-in on the same day, or the database write lock being
    held by another process.  It subclasses :class:`StateError` so callers
    that only distinguish validation / not-found / state still handle
    conflicts correctly.
    """
