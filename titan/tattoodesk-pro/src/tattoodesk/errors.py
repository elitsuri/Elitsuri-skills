"""Typed errors for TattooDesk Pro."""


class TattooError(Exception):
    """Base error; CLI prints it and exits 1, web returns 400."""


class ValidationError(TattooError):
    """Input fails a domain rule (age, money, dates, policy)."""


class ConflictError(TattooError):
    """Scheduling/stock/state conflict with existing data."""


class NotFoundError(TattooError):
    """Referenced record does not exist."""
