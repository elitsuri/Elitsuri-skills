"""DanceDesk Pro: local-first dance studio management.

Students with guardian contacts and waiver tracking, instructors and
studio rooms with floor-safety rules, membership plans and class
packs with credits, a weekly timetable generating dated sessions,
instructor/student/room conflict detection, cancellation and make-up
credit policy, waitlists, attendance, performances with cast,
costumes and ticket sales, costume loans with deposits, dancewear
retail with stock, payments and balances, instructor payroll and
revenue/utilization reports, CSV import/export and JSON backup.
Python 3.11+ standard library only; no network except the localhost
dashboard you start yourself.
"""
from .domain import (cancellation_outcome, format_cents, parse_date,
                     parse_datetime, payroll_cents)
from .errors import ConflictError, DanceError, NotFoundError, ValidationError
from .reports import Reports
from .services import DanceService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError", "DanceError", "DanceService", "NotFoundError",
    "Reports", "Store", "ValidationError", "__version__",
    "cancellation_outcome", "format_cents", "parse_date",
    "parse_datetime", "payroll_cents",
]
