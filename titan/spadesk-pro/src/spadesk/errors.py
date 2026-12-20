"""Exception types for SpaDesk Pro."""


class SpaError(Exception):
    """Base class for all SpaDesk Pro domain errors."""


class ValidationError(SpaError):
    """Input failed validation (shape, range, or format)."""


class NotFoundError(SpaError):
    """A referenced record does not exist."""


class ConflictError(SpaError):
    """Operation conflicts with current state: overlap, exhausted
    credits, expired consent/certification, contraindication,
    insufficient stock or gift-card balance, overpayment, unsafe
    room/treatment combination, or an illegal lifecycle transition."""
