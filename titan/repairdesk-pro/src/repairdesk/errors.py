"""Exception types for RepairDesk Pro.

All domain-level failures raise a subclass of :class:`RepairDeskError` so
callers (CLI, web UI) can map them to a single error path: validation and
domain errors exit with code 2 on the CLI and return a 4xx response on the
web API. Messages are safe to show to the user and never contain personal
data beyond what the user just typed.
"""

from __future__ import annotations


class RepairDeskError(Exception):
    """Base class for all expected RepairDesk failures.

    ``field`` optionally names the input field that caused the failure,
    which lets UIs highlight the offending input.
    """

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.field = field


class ValidationError(RepairDeskError):
    """Input failed validation (missing, malformed, or out of bounds)."""


class NotFoundError(RepairDeskError):
    """A referenced record does not exist."""


class DatabaseBusyError(RepairDeskError):
    """The database is locked by another connection; retry shortly."""


class ConflictError(RepairDeskError):
    """The operation conflicts with current state.

    Examples: duplicate unique value (email, SKU, serial), insufficient
    stock, or an illegal status transition.
    """
