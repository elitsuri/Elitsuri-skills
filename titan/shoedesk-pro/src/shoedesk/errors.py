"""Typed errors for ShoeDesk Pro. Each carries a stable code."""


class ShoeError(Exception):
    code = "SHOE_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(ShoeError):
    """Input fails a domain rule (money, dates, enums, quantities)."""
    code = "VALIDATION"


class ConflictError(ShoeError):
    """State, uniqueness, capacity or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(ShoeError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
