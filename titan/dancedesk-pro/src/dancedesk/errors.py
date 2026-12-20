"""Exception types for DanceDesk Pro."""


class DanceError(Exception):
    """Base class for all DanceDesk Pro domain errors."""


class ValidationError(DanceError):
    """Input failed validation."""


class NotFoundError(DanceError):
    """A referenced record does not exist."""


class ConflictError(DanceError):
    """Operation conflicts with current state (overlap, capacity,
    exhausted credits, expired waiver, insufficient stock,
    overpayment, or an illegal lifecycle transition)."""
