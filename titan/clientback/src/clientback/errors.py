"""Typed errors for ClientBack."""


class ClientBackError(Exception):
    """Base error with a user-safe message."""


class ValidationError(ClientBackError):
    """Input failed validation."""


class NotFoundError(ClientBackError):
    """Referenced record does not exist."""


class ConflictError(ClientBackError):
    """Operation conflicts with existing state (e.g. duplicate message)."""
