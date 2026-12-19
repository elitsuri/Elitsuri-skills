"""Exception hierarchy for CleaningDesk Pro.

Every expected, user-facing failure in the package is raised as a
subclass of :class:`CleaningDeskError` so callers (CLI, web layer,
embedding code) can catch one base type and show the message, while
still being able to distinguish validation problems from missing rows,
conflicts, illegal state transitions, and authentication failures.
"""

__all__ = [
    "CleaningDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
    "StateError",
    "AuthError",
    "LockedError",
]


class CleaningDeskError(Exception):
    """Base class for all expected CleaningDesk failures."""


class ValidationError(CleaningDeskError):
    """Input failed validation (bad format, range, or shape)."""


class NotFoundError(CleaningDeskError):
    """A referenced record does not exist."""


class ConflictError(CleaningDeskError):
    """The request conflicts with existing data (overlap, duplicate)."""


class StateError(CleaningDeskError):
    """The record is in a state that does not allow this operation."""


class AuthError(CleaningDeskError):
    """Authentication or authorization failed."""


class LockedError(StateError):
    """The database is locked by another connection.

    A subclass of :class:`StateError` so existing handlers keep
    working, while the web layer can map it to HTTP 503.
    """
