"""Exception types for GarageDesk Pro.

Every error raised deliberately by the application derives from
:class:`GarageError`, so callers (CLI, web, tests) can catch one base
class while still distinguishing validation, lookup, conflict, and
state-transition failures when they need to.
"""


class GarageError(Exception):
    """Base class for all GarageDesk Pro errors."""


class ValidationError(GarageError):
    """An input value is malformed or outside its allowed range."""


class NotFoundError(GarageError):
    """A referenced record does not exist."""


class ConflictError(GarageError):
    """The request conflicts with existing data.

    Examples: a duplicate unique value (plate, SKU, bay name), an
    overlapping appointment, insufficient stock, or an attempt to bill
    a work order that already has a non-void charge.
    """


class StateError(GarageError):
    """The requested state transition is not allowed from the current state."""


__all__ = [
    "GarageError",
    "ValidationError",
    "NotFoundError",
    "ConflictError",
    "StateError",
]
