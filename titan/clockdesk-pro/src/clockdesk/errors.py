"""Typed errors for ClockDesk Pro. Each carries a stable code."""


class ClockDeskError(Exception):
    code = "CLOCKDESK_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(ClockDeskError):
    """Input fails a domain rule (money, dates, enums, quantities)."""
    code = "VALIDATION"


class ConflictError(ClockDeskError):
    """State, uniqueness, capacity or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(ClockDeskError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
