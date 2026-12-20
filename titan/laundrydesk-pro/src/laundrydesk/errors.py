"""Typed errors for LaundryDesk Pro. Each carries a stable code."""


class LaundryError(Exception):
    code = "LAUNDRY_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(LaundryError):
    """Input fails a domain rule (money, dates, enums, capacities)."""
    code = "VALIDATION"


class ConflictError(LaundryError):
    """State, capacity, uniqueness or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(LaundryError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
