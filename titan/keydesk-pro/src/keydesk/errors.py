"""Typed errors for KeyDesk Pro. Each carries a stable code."""


class KeyDeskError(Exception):
    code = "KEYDESK_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(KeyDeskError):
    """Input fails a domain rule (money, dates, enums, quantities)."""
    code = "VALIDATION"


class ConflictError(KeyDeskError):
    """State, uniqueness, capacity or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(KeyDeskError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
