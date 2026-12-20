"""Exception types for CateringDesk Pro.

All errors raised deliberately by the service layer derive from
:class:`CateringError`, so callers (CLI, web UI, integrations) can
catch one base type and still distinguish validation problems,
missing records and state conflicts.
"""


class CateringError(Exception):
    """Base class for all CateringDesk Pro domain errors."""


class ValidationError(CateringError):
    """Input failed validation (empty name, bad date, out-of-range value)."""


class NotFoundError(CateringError):
    """A referenced record does not exist."""


class ConflictError(CateringError):
    """The operation conflicts with current state.

    Examples: a venue double-booked for overlapping confirmed events,
    a staff member assigned to two overlapping shifts, equipment
    reserved beyond the quantity owned, an illegal event lifecycle
    transition, confirming before the required deposit is paid, or
    overpaying an event balance.
    """
