"""Exception types for FloristDesk Pro.

All deliberate service-layer errors derive from :class:`FloristError`,
so callers can catch one base type and still distinguish validation
problems, missing records and state conflicts.
"""


class FloristError(Exception):
    """Base class for all FloristDesk Pro domain errors."""


class ValidationError(FloristError):
    """Input failed validation (empty name, bad date, out of range)."""


class NotFoundError(FloristError):
    """A referenced record does not exist."""


class ConflictError(FloristError):
    """The operation conflicts with current state.

    Examples: consuming more stems than are available (FEFO), a
    delivery slot or driver booked beyond capacity, an illegal order
    lifecycle transition, confirming an event order before its deposit
    is paid, exceeding a corporate credit limit, or overpaying.
    """
