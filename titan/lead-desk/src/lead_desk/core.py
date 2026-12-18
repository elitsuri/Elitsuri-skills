"""Core domain logic for Lead Desk.

Pure, dependency-free functions for validating, scoring, and
prioritizing leads. Standard library only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

STATUSES: tuple[str, ...] = (
    "new",
    "contacted",
    "replied",
    "meeting",
    "won",
    "lost",
    "do_not_contact",
)

_TERMINAL_STATUSES: frozenset[str] = frozenset({"won", "lost", "do_not_contact"})

_STATUS_BONUS: dict[str, int] = {
    "new": 10,
    "contacted": 5,
    "replied": 20,
    "meeting": 25,
}


@dataclass
class Lead:
    """A single sales lead."""

    name: str
    business_type: str = ""
    source: str = ""
    status: str = "new"
    interest: int = 50
    last_contact: str | None = None  # ISO date, e.g. "2026-12-18"
    followups_sent: int = 0
    notes: str = ""


def validate_lead(lead: Lead) -> list[str]:
    """Return a list of validation errors for ``lead`` (empty if valid)."""
    errors: list[str] = []

    if not lead.name or not lead.name.strip():
        errors.append("name must not be empty")

    if lead.status not in STATUSES:
        errors.append(f"invalid status: {lead.status!r}")

    if not 0 <= lead.interest <= 100:
        errors.append("interest must be between 0 and 100")

    if lead.followups_sent < 0:
        errors.append("followups_sent must not be negative")

    if lead.last_contact is not None:
        try:
            date.fromisoformat(lead.last_contact)
        except (ValueError, TypeError):
            errors.append("last_contact must be a valid ISO date")

    return errors


def days_since_contact(lead: Lead, today: date) -> int | None:
    """Return days elapsed since ``last_contact``, or ``None`` if unset/invalid."""
    if lead.last_contact is None:
        return None
    try:
        last = date.fromisoformat(lead.last_contact)
    except (ValueError, TypeError):
        return None
    return (today - last).days


def is_due(lead: Lead, today: date) -> bool:
    """Return whether ``lead`` is due for follow-up on ``today``."""
    if lead.status in _TERMINAL_STATUSES:
        return False

    if lead.status == "contacted" and lead.followups_sent >= 3:
        return False

    if lead.status == "new":
        return True

    days = days_since_contact(lead, today)

    if lead.status in ("replied", "meeting"):
        return days is None or days >= 1

    if lead.status == "contacted":
        return days is None or days >= 2

    return False


def score_lead(lead: Lead, today: date) -> int:
    """Return a priority score in the range 0-100 for ``lead``.

    Terminal leads (won/lost/do_not_contact) always score 0.
    Otherwise: interest * 0.6 + status bonus + 10 if due,
    rounded and clamped to 0-100.
    """
    if lead.status in _TERMINAL_STATUSES:
        return 0

    raw = lead.interest * 0.6 + _STATUS_BONUS.get(lead.status, 0)
    if is_due(lead, today):
        raw += 10

    return max(0, min(100, round(raw)))


def due_leads(leads: list[Lead], today: date) -> list[Lead]:
    """Return only due leads, sorted by score descending, then name ascending."""
    due = [lead for lead in leads if is_due(lead, today)]
    return sorted(due, key=lambda lead: (-score_lead(lead, today), lead.name))
