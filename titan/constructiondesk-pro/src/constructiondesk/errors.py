"""Exception types for ConstructionDesk Pro.

All errors raised deliberately by the core library derive from
:class:`ConstructionDeskError`, so callers (CLI, web UI, reports) can
catch one base class and still distinguish validation problems,
missing records and state conflicts.
"""


class ConstructionDeskError(Exception):
    """Base class for every error raised by ConstructionDesk Pro."""


class ValidationError(ConstructionDeskError):
    """Input failed validation (bad format, out of range, missing text)."""


class NotFoundError(ConstructionDeskError):
    """A referenced record does not exist."""


class ConflictError(ConstructionDeskError):
    """The request conflicts with current state.

    Examples: illegal status transitions, starting a task whose
    dependency is not done, using more material than was received,
    invoicing beyond the revised contract value, overpaying an
    invoice, or voiding a record that is already void.
    """
