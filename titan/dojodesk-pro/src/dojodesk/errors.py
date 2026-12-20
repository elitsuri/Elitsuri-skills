"""Typed exception types for DojoDesk Pro."""


class DojoError(Exception):
    """Base class for all DojoDesk Pro domain errors."""


class ValidationError(DojoError):
    """Input failed validation (shape, range, or format)."""


class NotFoundError(DojoError):
    """A referenced record does not exist."""


class ConflictError(DojoError):
    """Operation conflicts with current state: overlap, exhausted
    credits, expired waiver/medical/certificate, unmet rank/age/safety
    requirement, insufficient stock, overpayment, unsafe area/class
    combination, or an illegal lifecycle transition."""
