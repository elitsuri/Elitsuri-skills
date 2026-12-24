"""Typed errors for FrameDesk Pro. Each carries a stable code."""


class FrameDeskError(Exception):
    code = "FRAMEDESK_ERROR"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class ValidationError(FrameDeskError):
    """Input fails a domain rule (money, geometry, dates, enums)."""
    code = "VALIDATION"


class ConflictError(FrameDeskError):
    """State, uniqueness, stock or scheduling conflict."""
    code = "CONFLICT"


class NotFoundError(FrameDeskError):
    """Referenced record does not exist."""
    code = "NOT_FOUND"
