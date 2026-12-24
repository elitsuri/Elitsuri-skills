"""Typed errors for BikeDesk Pro. Each carries a stable code."""


class BikeDeskError(Exception):
    code = "BIKEDESK_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(BikeDeskError):
    """Input fails a domain rule (money, dates, enums, quantities)."""
    code = "VALIDATION"


class ConflictError(BikeDeskError):
    """State, uniqueness, capacity or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(BikeDeskError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
