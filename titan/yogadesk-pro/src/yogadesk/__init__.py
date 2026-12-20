"""YogaDesk Pro: local-first yoga/pilates studio management.

Members with level, health flags and waiver tracking; instructors
with specialties, certifications and availability; rooms with mats,
reformers, aerial rigs and heating, guarded by equipment safety
rules; unlimited plans, class packs and intro offers with a credit
ledger and membership freeze; weekly timetable, conflict detection,
booking window, cancellation/no-show policy, waitlists and check-in;
private sessions and workshops; retail and prop rentals with
deposits; invoices with configurable VAT, payments and arrears;
instructor payroll; reports; CSV import/export and JSON backup.
Python 3.11+ standard library only; no network except the localhost
dashboard you start yourself.
"""
from .domain import (cancellation_outcome, format_cents, parse_date,
                     parse_datetime, tax_cents)
from .errors import (ConflictError, NotFoundError, ValidationError,
                     YogaError)
from .reports import Reports
from .services import YogaService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError", "NotFoundError", "Reports", "Store",
    "ValidationError", "YogaError", "YogaService", "__version__",
    "cancellation_outcome", "format_cents", "parse_date",
    "parse_datetime", "tax_cents",
]
