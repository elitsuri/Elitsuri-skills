"""Typed errors for DiveDesk Pro. Each carries a stable code."""


class DiveDeskError(Exception):
    code = "DIVEDESK_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(DiveDeskError):
    """Input fails a domain rule (money, dates, enums, gas mixes)."""
    code = "VALIDATION"


class ConflictError(DiveDeskError):
    """State, uniqueness, capacity or safety-gate conflict."""
    code = "CONFLICT"


class NotFoundError(DiveDeskError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
