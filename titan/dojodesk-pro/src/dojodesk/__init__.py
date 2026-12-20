"""DojoDesk Pro: local-first martial arts dojo management.

Students with belt ranks, disciplines, guardian contacts, medical and
waiver expiry; instructors with disciplines, rank, certifications and
availability; training areas with surface safety rules; class types
with rank/age requirements; enforced sparring/weapons safety;
memberships and class packs with a credit ledger and freeze; belt
grading exams with eligibility and certificates; conflict-safe
scheduling with waitlists; private lessons; seminars; retail;
equipment loans with deposits; VAT invoices and payments; instructor
payroll; reports; CSV import/export and JSON backup.

Python 3.11+ standard library only; no network except the localhost
dashboard you start yourself. Money is integer cents; datetimes are
naive UTC (aware inputs are converted).
"""
from .domain import (RANKS, cancellation_outcome, format_cents,
                     next_rank, parse_date, parse_datetime, tax_cents)
from .errors import ConflictError, DojoError, NotFoundError, ValidationError
from .reports import Reports
from .services import DojoService
from .store import Store

__version__ = "1.0.0"

__all__ = [
    "ConflictError", "DojoError", "DojoService", "NotFoundError",
    "RANKS", "Reports", "Store", "ValidationError", "__version__",
    "cancellation_outcome", "format_cents", "next_rank", "parse_date",
    "parse_datetime", "tax_cents",
]
