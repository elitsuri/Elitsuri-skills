"""Aggregate reporting for Lead Desk.

Pure, dependency-free summaries over a collection of leads.
Standard library only. No personal details (names, notes, sources)
ever appear in a summary or its formatted form — only counts,
rates, and averages.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

from .core import STATUSES, Lead, is_due

__all__ = ["summarize", "format_summary"]


def summarize(leads: Iterable[Lead], today: date) -> dict[str, Any]:
    """Return aggregate metrics for ``leads`` as of ``today``.

    Keys:
        total: number of leads.
        by_status: count per status in ``STATUSES``, including zeros.
            A lead whose status is not in ``STATUSES`` counts toward
            ``total`` only (it is not silently bucketed elsewhere).
        due: number of leads due for follow-up (``is_due``).
        won: number of leads with status ``"won"``.
        conversion_rate: ``won / total`` rounded to 4 decimals,
            or ``0.0`` when there are no leads.
        avg_interest: mean ``interest`` rounded to 1 decimal,
            or ``0.0`` when there are no leads.
    """
    by_status: dict[str, int] = {status: 0 for status in STATUSES}
    total = 0
    due = 0
    won = 0
    interest_sum = 0.0

    for lead in leads:
        total += 1
        if lead.status in by_status:
            by_status[lead.status] += 1
        if lead.status == "won":
            won += 1
        if is_due(lead, today):
            due += 1
        interest_sum += lead.interest

    if total == 0:
        return {
            "total": 0,
            "by_status": by_status,
            "due": 0,
            "won": 0,
            "conversion_rate": 0.0,
            "avg_interest": 0.0,
        }

    return {
        "total": total,
        "by_status": by_status,
        "due": due,
        "won": won,
        "conversion_rate": round(won / total, 4),
        "avg_interest": round(interest_sum / total, 1),
    }


def format_summary(summary: Mapping[str, Any]) -> str:
    """Format a summary dict from :func:`summarize` as Hebrew lines.

    Missing keys default to zero, so a partial summary still renders.
    Contains aggregate numbers only — never personal details.
    """
    total = int(summary.get("total", 0))
    due = int(summary.get("due", 0))
    won = int(summary.get("won", 0))
    conversion_pct = float(summary.get("conversion_rate", 0.0)) * 100
    avg_interest = float(summary.get("avg_interest", 0.0))

    return "\n".join(
        [
            f"סך לידים: {total}",
            f"ממתינים לפולואפ: {due}",
            f"נסגרו: {won}",
            f"אחוז סגירה: {conversion_pct:.1f}%",
            f"עניין ממוצע: {avg_interest:.1f}",
        ]
    )
