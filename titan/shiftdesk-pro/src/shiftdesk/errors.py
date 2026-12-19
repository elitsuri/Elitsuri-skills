"""Exception hierarchy for ShiftDesk Pro.

All errors raised by the domain, store, and service layers derive from
ShiftDeskError so callers (CLI, web UI) can catch one base type and map
subclasses to appropriate responses.
"""


class ShiftDeskError(Exception):
    """Base class for all ShiftDesk Pro errors."""


class ValidationError(ShiftDeskError):
    """Input failed validation (bad bounds, malformed date, empty name...)."""


class NotFoundError(ShiftDeskError):
    """A referenced record does not exist."""


class ConflictError(ShiftDeskError):
    """The operation conflicts with existing state (e.g. duplicate row)."""


class AuthError(ShiftDeskError):
    """Authentication or authorization failed."""
