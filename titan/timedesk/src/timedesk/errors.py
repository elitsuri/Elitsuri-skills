"""Typed errors for TimeDesk. Every user-facing failure is one of these."""


class TimeDeskError(Exception):
    """Base class for all expected, user-facing TimeDesk errors."""


class ValidationError(TimeDeskError):
    """Input failed validation (bad name, rate, date, duration, ...)."""


class NotFoundError(TimeDeskError):
    """A referenced client, project, or entry does not exist."""


class ConflictError(TimeDeskError):
    """The request conflicts with existing data (e.g. duplicate name)."""


class StateError(TimeDeskError):
    """The timer state machine rejected the transition."""


class AuthError(TimeDeskError):
    """Web authentication is missing or invalid."""
