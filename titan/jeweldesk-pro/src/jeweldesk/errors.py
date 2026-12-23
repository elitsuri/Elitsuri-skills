"""Typed errors for JewelDesk Pro. Each carries a stable code."""


class JewelDeskError(Exception):
    code = "JEWELDESK_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(JewelDeskError):
    """Input fails a domain rule (money, dates, enums, quantities)."""
    code = "VALIDATION"


class ConflictError(JewelDeskError):
    """State, uniqueness, capacity or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(JewelDeskError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
