"""Exception types for BakeryDesk Pro.

All errors raised deliberately by the service layer derive from
:class:`BakeryError`, so callers (CLI, web UI, integrations) can catch
one base type and still distinguish validation problems, missing
records and state conflicts.
"""


class BakeryError(Exception):
    """Base class for all BakeryDesk Pro domain errors."""


class ValidationError(BakeryError):
    """Input failed validation (empty name, bad date, out-of-range)."""


class NotFoundError(BakeryError):
    """A referenced record does not exist."""


class ConflictError(BakeryError):
    """The operation conflicts with current state.

    Examples: consuming more ingredient stock than is available,
    selling more finished goods than were produced, an oven/station
    booked beyond its capacity for a time window, a baker assigned to
    two overlapping shifts, an illegal production or cake-order
    lifecycle transition, confirming a cake order before its deposit
    is paid, or overpaying a balance.
    """
