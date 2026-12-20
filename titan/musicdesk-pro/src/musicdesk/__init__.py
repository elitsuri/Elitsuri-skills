"""MusicDesk Pro: local-first music school / private lessons studio
management. Single-file SQLite storage, integer-cents money, lesson
packages with credits, recurring weekly slots, teacher/student/room
conflict detection, cancellation and make-up policy, payments and
balances, instrument rentals, accessory sales, practice logs and
payroll/revenue/utilization reports. Python 3.11+ standard library
only; no network except the localhost dashboard you start yourself.
"""
from .domain import (cancellation_outcome, format_cents, parse_date,
                     parse_datetime, payroll_cents)
from .errors import ConflictError, MusicError, NotFoundError, ValidationError
from .reports import Reports
from .services import MusicService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError", "MusicError", "MusicService", "NotFoundError",
    "Reports", "Store", "ValidationError", "__version__",
    "cancellation_outcome", "format_cents", "parse_date",
    "parse_datetime", "payroll_cents",
]
