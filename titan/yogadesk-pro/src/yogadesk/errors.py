"""Exception types for YogaDesk Pro."""


class YogaError(Exception):
    """Base class for all YogaDesk Pro domain errors."""


class ValidationError(YogaError):
    """Input failed validation."""


class NotFoundError(YogaError):
    """A referenced record does not exist."""


class ConflictError(YogaError):
    """Operation conflicts with current state (overlap, capacity,
    exhausted credits, expired waiver, insufficient stock,
    overpayment, unsafe room/class combination, or an illegal
    lifecycle transition)."""
