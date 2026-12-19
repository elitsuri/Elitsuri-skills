"""Exception hierarchy for PropertyDesk Pro.

All errors raised by the domain, store, and service layers derive from
:class:`PropertyDeskError`, so callers (CLI, web UI, CSV import) can
catch one base type and map subclasses to appropriate responses without
leaking tracebacks or raw ``sqlite3`` errors.

Hierarchy (per the integration contract):

- ``PropertyDeskError`` -- base class for every domain failure.
- ``ValidationError`` -- input failed validation (bad type, bounds,
  malformed date/period/email, empty required text, ...).
- ``NotFoundError`` -- a referenced record does not exist.
- ``StateError`` -- the operation is not allowed in the record's
  current state (e.g. resolving a closed maintenance request, using a
  closed store).
- ``ConflictError`` -- a subclass of ``StateError`` for operations that
  conflict with existing state (duplicate unit label, overlapping
  active lease, database write lock held by another process).
"""

__all__ = [
    "PropertyDeskError",
    "ValidationError",
    "NotFoundError",
    "StateError",
    "ConflictError",
]


class PropertyDeskError(Exception):
    """Base class for all PropertyDesk Pro errors."""


class ValidationError(PropertyDeskError):
    """Input failed validation (bad bounds, malformed date, empty name...)."""


class NotFoundError(PropertyDeskError):
    """A referenced record does not exist."""


class StateError(PropertyDeskError):
    """The operation is not allowed in the record's current state."""


class ConflictError(StateError):
    """The operation conflicts with existing state.

    Examples: a duplicate unit label within a property, an overlapping
    active lease on the same unit, or the database write lock being
    held by another process.  It subclasses :class:`StateError` so
    callers that only distinguish validation / not-found / state still
    handle conflicts correctly.
    """
