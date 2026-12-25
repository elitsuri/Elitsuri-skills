"""Typed errors for SkiDesk Pro. Each carries a stable code."""


class SkiDeskError(Exception):
    code = "SKIDESK_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(SkiDeskError):
    """Input fails a domain rule (money, dates, enums, quantities)."""
    code = "VALIDATION"


class ConflictError(SkiDeskError):
    """State, uniqueness, capacity or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(SkiDeskError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
