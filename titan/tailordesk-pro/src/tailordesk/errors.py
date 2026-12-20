"""Typed errors for TailorDesk Pro. Each carries a stable code."""


class TailorError(Exception):
    code = "TAILOR_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(TailorError):
    """Input fails a domain rule (money, dates, enums, ranges)."""
    code = "VALIDATION"


class ConflictError(TailorError):
    """State, schedule, stock or balance conflict."""
    code = "CONFLICT"


class NotFoundError(TailorError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
