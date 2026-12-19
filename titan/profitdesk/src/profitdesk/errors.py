"""Typed errors for ProfitDesk. Messages never contain secrets."""


class ProfitDeskError(Exception):
    """Base class for all expected ProfitDesk errors."""


class ValidationError(ProfitDeskError):
    """Input failed validation (bad money, percent, name, ...)."""


class NotFoundError(ProfitDeskError):
    """A requested product does not exist."""


class ConflictError(ProfitDeskError):
    """A uniqueness or state conflict (for example a duplicate SKU)."""


class AuthError(ProfitDeskError):
    """Web authentication is missing or invalid."""
