"""Typed errors for NailDesk Pro."""


class NailError(Exception):
    """Base error; CLI prints it and exits 1, web returns 400."""


class ValidationError(NailError):
    """Input fails a domain rule (age, money, dates, policy)."""


class ConflictError(NailError):
    """Scheduling/stock/state conflict with existing data."""


class NotFoundError(NailError):
    """Referenced record does not exist."""
