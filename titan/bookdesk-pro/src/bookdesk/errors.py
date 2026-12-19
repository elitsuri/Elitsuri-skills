"""Exception hierarchy for BookDesk Pro.

All errors raised by the domain, store, and service layers derive from
:class:`BookDeskError` so callers (CLI, web UI) can catch one base type
and map subclasses to appropriate responses without leaking tracebacks.
"""

__all__ = [
    "BookDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
    "StateError",
    "AuthError",
]


class BookDeskError(Exception):
    """Base class for all BookDesk Pro errors."""


class ValidationError(BookDeskError):
    """Input failed validation (bad bounds, malformed date, empty name...)."""


class NotFoundError(BookDeskError):
    """A referenced record does not exist."""


class ConflictError(BookDeskError):
    """The operation conflicts with existing state (e.g. a double booking,
    or the database write lock is held by another process)."""


class StateError(BookDeskError):
    """The operation is not allowed in the record's current state
    (e.g. cancelling a completed booking, booking an inactive service)."""


class AuthError(BookDeskError):
    """Authentication or authorization failed."""
