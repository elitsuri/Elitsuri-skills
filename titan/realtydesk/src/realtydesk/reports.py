"""Plain-text Hebrew reports (dashboard, call-back list, matches)."""
from __future__ import annotations

from datetime import date

from .domain import (
    KIND_LABELS_HE, STATUS_LABELS_HE, format_ils, format_rooms,
    follow_up_state, whatsapp_message,
)
from . import services


def _client_line(client, today):
    state = follow_up_state(client, today)
    marker = {"overdue": "⚠️ באיחור", "today": "📞 היום",
              "upcoming": "בקרוב"}.get(state, "")
    when = client.follow_up_date.isoformat() if client.follow_up_date else "—"
    return (f"#{client.id} {client.name} | {client.phone} | "
            f"{KIND_LABELS_HE[client.kind]} | "
            f"{STATUS_LABELS_HE[client.status]} | "
            f"תקציב עד {format_ils(client.budget_max)} | "
            f"מעקב: {when} {marker}").rstrip()


def _property_line(prop):
    kind = "למכירה" if prop.listing_type == "sale" else "להשכרה"
    return (f"#{prop.id} {prop.location} | {kind} | "
            f"{format_ils(prop.price)} | {format_rooms(prop.rooms)} חדרים | "
            f"קומה {prop.floor} | בעלים: {prop.owner_name or '—'} "
            f"{prop.owner_phone}")


def _match_block(match, with_whatsapp=False):
    lines = [
        f"ציון {match.score}/100 — {match.client.name} ({match.client.phone})"
        f" ↔ {match.property.location} ({format_ils(match.property.price)})",
    ]
    lines += [f"  ✓ {r}" for r in match.reasons]
    lines += [f"  ! {w}" for w in match.warnings]
    if with_whatsapp:
        lines.append("  הודעת WhatsApp מוכנה לשליחה (לא נשלחת אוטומטית):")
        lines += [f"  | {line}"
                  for line in whatsapp_message(match).splitlines()]
    return "\n".join(lines)


def dashboard_report(store, today=None):
    today = today or date.today()
    data = services.dashboard(store, today)
    pipeline = " | ".join(
        f"{STATUS_LABELS_HE[s]}: {n}" for s, n in data["pipeline"].items())
    lines = [
        f"RealtyDesk — לוח בקרה ({data['date']})",
        f"לקוחות: {data['clients_total']} (פתוחים: {data['clients_open']})",
        f"צנרת לקוחות: {pipeline}",
        f"נכסים פעילים: {data['properties_active']} "
        f"(למכירה: {data['properties_for_sale']}, "
        f"להשכרה: {data['properties_for_rent']})",
        f"התאמות: {data['matches_total']} "
        f"({data['clients_with_matches']} לקוחות, "
        f"{data['properties_with_matches']} נכסים)",
        f"לקוחות פתוחים בלי התאמה: {data['clients_without_matches']}",
        f"מעקבים באיחור: {data['overdue_follow_ups']} | "
        f"להתקשר היום: {data['due_today']} | "
        f"בשבוע הקרוב: {data['upcoming_follow_ups']}",
    ]
    return "\n".join(lines)


def call_back_report(store, today=None, include_upcoming=False):
    today = today or date.today()
    due = services.call_back_list(store, today, include_upcoming)
    if not due:
        return "אין לקוחות שצריך לחזור אליהם היום. 🎉"
    lines = [f"מי להתקשר אליו היום ({today.isoformat()}): {len(due)} לקוחות"]
    lines += [_client_line(c, today) for c in due]
    return "\n".join(lines)


def matches_report(store, with_whatsapp=False):
    matches = services.every_match(store)
    if not matches:
        return "אין התאמות כרגע."
    lines = [f"כל ההתאמות ({len(matches)}):"]
    lines += [_match_block(m, with_whatsapp) for m in matches]
    return "\n\n".join(lines)


def full_report(store, today=None, with_whatsapp=False):
    today = today or date.today()
    clients = store.list_clients()
    properties = store.list_properties()
    sections = [dashboard_report(store, today), "",
                call_back_report(store, today, include_upcoming=True), "",
                f"לקוחות ({len(clients)}):"]
    sections += [_client_line(c, today) for c in clients] or ["(אין)"]
    sections += ["", f"נכסים ({len(properties)}):"]
    sections += [_property_line(p) for p in properties] or ["(אין)"]
    sections += ["", matches_report(store, with_whatsapp)]
    return "\n".join(sections)
