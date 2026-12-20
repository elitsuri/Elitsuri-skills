"""Typed errors for WeddingDesk Pro. Each carries a stable code."""


class WeddingError(Exception):
    code = "WEDDING_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(WeddingError):
    """Input fails a domain rule (money, dates, enums, capacities)."""
    code = "VALIDATION"


class ConflictError(WeddingError):
    """Double-booking, capacity, stock or state conflict."""
    code = "CONFLICT"


class NotFoundError(WeddingError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
