"""Typed errors for PhotoDesk Pro. Each carries a stable code."""


class PhotoError(Exception):
    code = "PHOTO_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(PhotoError):
    """Input fails a domain rule (money, dates, enums, capacities)."""
    code = "VALIDATION"


class ConflictError(PhotoError):
    """Double-booking, capacity, stock or state conflict."""
    code = "CONFLICT"


class NotFoundError(PhotoError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
