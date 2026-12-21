"""Typed errors for WatchDesk Pro. Each carries a stable code."""


class WatchError(Exception):
    code = "WATCH_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(WatchError):
    """Input fails a domain rule (money, dates, enums, quantities)."""
    code = "VALIDATION"


class ConflictError(WatchError):
    """State, uniqueness, capacity or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(WatchError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
