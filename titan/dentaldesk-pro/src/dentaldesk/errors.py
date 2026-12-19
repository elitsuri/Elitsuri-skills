"""Exception types for DentalDesk Pro.

All errors raised deliberately by the core library derive from
:class:`DentalDeskError`, so callers (CLI, GUI, reports) can catch one
base class and still distinguish validation problems, missing records
and state conflicts.
"""


class DentalDeskError(Exception):
    """Base class for every error raised by DentalDesk Pro."""


class ValidationError(DentalDeskError):
    """Input failed validation (bad format, out of range, missing text)."""


class NotFoundError(DentalDeskError):
    """A referenced record does not exist."""


class ConflictError(DentalDeskError):
    """The request conflicts with current state.

    Examples: overlapping appointments, duplicate unique values,
    illegal status transitions, insufficient stock, or an operation
    that would drive a patient balance negative.
    """
