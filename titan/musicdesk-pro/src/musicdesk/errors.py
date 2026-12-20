"""Exception types for MusicDesk Pro."""


class MusicError(Exception):
    """Base class for all MusicDesk Pro domain errors."""


class ValidationError(MusicError):
    """Input failed validation."""


class NotFoundError(MusicError):
    """A referenced record does not exist."""


class ConflictError(MusicError):
    """Operation conflicts with current state (overlap, capacity,
    exhausted credits, double rental, insufficient stock, overpayment,
    or an illegal lifecycle transition)."""
