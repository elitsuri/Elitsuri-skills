"""Typed errors for BarberDesk Pro."""


class BarberError(Exception):
    """Base error; CLI prints it and exits 1, web returns 400."""


class ValidationError(BarberError):
    """Input fails a domain rule (money, dates, policy, consent)."""


class ConflictError(BarberError):
    """Scheduling/stock/state conflict with existing data."""


class NotFoundError(BarberError):
    """Referenced record does not exist."""
