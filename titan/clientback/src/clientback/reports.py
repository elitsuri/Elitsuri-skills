"""Plain-text report formatting shared by the CLI."""

from __future__ import annotations

from datetime import date

from .domain import format_money
from .services import ClientBackService


def dashboard_text(service: ClientBackService, today: date) -> str:
    d = service.dashboard(today)
    lines = [
        f"ClientBack dashboard - {d['today']}",
        f"Clients: {d['clients']}   Visits: {d['visits']}",
        f"Invite back today: {d['due_today']}   Birthdays this week: {d['birthdays_this_week']}",
        f"Messages marked sent: {d['messages_sent']}   "
        f"Clients returned: {d['clients_returned']} ({d['return_rate']:.0%})",
        f"This month: {d['visits_this_month']} visits, "
        f"revenue {format_money(d['revenue_this_month_cents'])}",
    ]
    return "\n".join(lines)


def report_text(service: ClientBackService, today: date) -> str:
    parts = [dashboard_text(service, today), "", "Most loyal clients:"]
    loyal = service.most_loyal(10)
    if not loyal:
        parts.append("  (no visits yet)")
    for e in loyal:
        parts.append(f"  {e.client.name}: {e.visit_count} visits, "
                     f"total {format_money(e.total_cents)}, last {e.last_day}")
    parts += ["", f"Revenue by treatment ({today.year}-{today.month:02d}):"]
    revenue = service.revenue_by_treatment(today.year, today.month)
    if not revenue:
        parts.append("  (no visits this month)")
    for e in revenue:
        parts.append(f"  {e.treatment}: {e.visit_count} visits, "
                     f"total {format_money(e.total_cents)}, "
                     f"average {format_money(e.average_cents)}")
    stats = service.return_stats()
    parts += ["", "Win-back results:",
              f"  {stats.messages_sent} messages to {stats.clients_messaged} clients, "
              f"{stats.clients_returned} returned ({stats.return_rate:.0%})"]
    return "\n".join(parts)
