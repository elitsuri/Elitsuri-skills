"""Exception types for PhysioDesk Pro.

All errors raised deliberately by the service layer derive from
:class:`PhysioError`, so callers (CLI, web UI, integrations) can catch
one base type and still distinguish validation problems, missing
records and state conflicts.
"""


class PhysioError(Exception):
    """Base class for all PhysioDesk Pro domain errors."""


class ValidationError(PhysioError):
    """Input failed validation (empty name, bad date, out-of-range value)."""


class NotFoundError(PhysioError):
    """A referenced record does not exist."""


class ConflictError(PhysioError):
    """The operation conflicts with current state.

    Examples: double-booking a therapist, room or patient, completing
    an appointment twice, consuming an expired package, overpaying a
    charge, or an illegal claim-status transition.
    """
