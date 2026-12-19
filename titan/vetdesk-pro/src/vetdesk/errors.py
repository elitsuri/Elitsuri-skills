"""Exception hierarchy for VetDesk Pro.

All user-facing failures raised by the domain and store layers derive from
:class:`VetDeskError`, so callers (CLI, GUI, services) can catch one base
class and still distinguish validation, lookup, and conflict problems.
"""


class VetDeskError(Exception):
    """Base class for every expected VetDesk Pro failure."""


class ValidationError(VetDeskError):
    """Input failed validation (bad type, range, format, or choice)."""


class NotFoundError(VetDeskError):
    """A referenced record does not exist."""


class ConflictError(VetDeskError):
    """The operation conflicts with existing state.

    Examples: double-booking a veterinarian, an illegal appointment status
    transition, or a duplicate unique value.
    """
