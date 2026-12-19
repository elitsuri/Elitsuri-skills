"""Exception types for HotelDesk Pro.

Every error raised deliberately by the application derives from
:class:`HotelDeskError`, so callers (CLI, web) can catch one base class
and present the message without leaking a stack trace.
"""


class HotelDeskError(Exception):
    """Base class for all HotelDesk Pro errors."""


class ValidationError(HotelDeskError):
    """Raised when user-supplied input fails validation."""


class NotFoundError(HotelDeskError):
    """Raised when a requested record does not exist."""


class ConflictError(HotelDeskError):
    """Raised when an operation conflicts with the current state.

    Examples: overlapping reservations, booking an out-of-order room,
    or attempting a state transition that is not allowed.
    """


__all__ = [
    "HotelDeskError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
]
