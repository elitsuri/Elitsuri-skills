"""Exception types for PetDesk Pro."""


class PetError(Exception):
    """Base class for all PetDesk Pro domain errors."""


class ValidationError(PetError):
    """Input failed validation."""


class NotFoundError(PetError):
    """A referenced record does not exist."""


class ConflictError(PetError):
    """Operation conflicts with current state (overlap, stock, credit,
    expired vaccination, illegal lifecycle transition, overpayment)."""
