"""Exception types for OptiDesk Pro.

All errors raised deliberately by the service layer derive from
:class:`OptiError`, so callers (CLI, web UI, integrations) can catch
one base type and still distinguish validation problems, missing
records and state conflicts.
"""


class OptiError(Exception):
    """Base class for all OptiDesk Pro domain errors."""


class ValidationError(OptiError):
    """Input failed validation (empty name, bad date, out-of-range value)."""


class NotFoundError(OptiError):
    """A referenced record does not exist."""


class ConflictError(OptiError):
    """The operation conflicts with current state.

    Examples: double-booking an optometrist or room, an illegal order
    lifecycle transition, reserving an out-of-stock frame, overpaying
    an order, or cancelling an order that still holds a deposit.
    """
