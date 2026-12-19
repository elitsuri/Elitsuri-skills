"""Exception types for SalonDesk Pro.

All errors raised deliberately by the service layer derive from
:class:`SalonError`, so callers (CLI, web UI, integrations) can catch one
base type and still distinguish validation problems, missing records and
state conflicts.
"""


class SalonError(Exception):
    """Base class for all SalonDesk Pro domain errors."""


class ValidationError(SalonError):
    """Input failed validation (empty name, bad date, out-of-range amount)."""


class NotFoundError(SalonError):
    """A referenced record does not exist."""


class ConflictError(SalonError):
    """The operation conflicts with current state.

    Examples: double-booking a stylist or station, completing an
    appointment twice, overpaying a charge, or selling stock that is
    not available.
    """
