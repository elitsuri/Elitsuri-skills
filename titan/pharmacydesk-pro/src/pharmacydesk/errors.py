"""Exception types for PharmacyDesk Pro."""


class PharmacyDeskError(Exception):
    """Base class for all expected PharmacyDesk errors."""


class ValidationError(PharmacyDeskError):
    """Raised when caller-supplied input is invalid."""


class NotFoundError(PharmacyDeskError):
    """Raised when a requested record does not exist."""


class ConflictError(PharmacyDeskError):
    """Raised when an operation conflicts with current state."""
