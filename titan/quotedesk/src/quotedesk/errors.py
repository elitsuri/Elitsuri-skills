"""Typed errors for QuoteDesk."""


class QuoteDeskError(Exception):
    """Base class for all expected, user-facing errors."""


class ValidationError(QuoteDeskError):
    """Input failed validation."""


class NotFoundError(QuoteDeskError):
    """A requested record does not exist."""


class StateError(QuoteDeskError):
    """An operation is not allowed in the record's current state."""


class AuthError(QuoteDeskError):
    """Web authentication failed or is not configured."""
