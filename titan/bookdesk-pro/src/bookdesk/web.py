"""Local web UI for BookDesk Pro (standard library only).

Security model
--------------
* An auth ``token`` of at least 16 characters is mandatory; the server
  refuses to start without one, so it can never run unauthenticated.
* Authentication is either ``Authorization: Bearer <token>`` or a
  session cookie issued by ``POST /login`` (the token travels in the
  form body, never in a URL).  Token comparison uses
  :func:`hmac.compare_digest` on UTF-8 bytes.
* The session id rotates on login (any pre-login anonymous id is
  discarded), the cookie is ``HttpOnly`` and ``SameSite=Strict``, and
  sessions expire after 12 hours with a bounded session table.
* Every POST -- login, logout, and all actions, whether authenticated
  by cookie or by Bearer header -- requires a CSRF token in the
  ``csrf_token`` form field.  CSRF tokens are HMACs, under a separate
  random server secret (never the auth token, so a leaked CSRF token
  is not an offline oracle for guessing the auth token), of the session
  id, or of a fixed label for Bearer requests.  Authenticated pages
  embed the matching token in every form.
* The ``Host`` header must be on an allowlist (the bind host plus
  localhost/127.0.0.1/::1 variants by default), which blocks
  DNS-rebinding style attacks.  Binding a wildcard address does not
  widen the allowlist.
* Failed logins (and failed Bearer attempts) are throttled per
  client IP: after a small failure budget each further attempt is
  delayed exponentially (capped), and a success resets the budget.
  Concurrent handler threads are capped with a semaphore; excess
  connections wait briefly, then get ``503``.
* Request bodies are capped at 256 KiB, only GET/POST are accepted,
  all user data is HTML-escaped, error pages show plain messages
  without tracebacks, and responses carry a restrictive CSP
  (``default-src 'none'`` with inline style only), nosniff,
  frame-deny, and no-referrer headers.
* The auth token never appears in URLs, links, pages, or logs;
  request logging is disabled entirely.

This is a local, single-operator UI.  If it is ever exposed beyond a
trusted network it should sit behind a TLS-terminating reverse proxy.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import inspect
import re
import secrets
import socket
import sys
import threading
import time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

from .domain import format_minutes, parse_time, validate_date
from .errors import (
    AuthError,
    BookDeskError,
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)

__all__ = [
    "make_server",
    "serve",
    "MAX_BODY_BYTES",
    "MIN_TOKEN_LENGTH",
    "MAX_HANDLER_THREADS",
    "LOGIN_MAX_FAILURES",
    "LOGIN_DELAY_BASE_SECONDS",
    "LOGIN_DELAY_MAX_SECONDS",
]

MAX_BODY_BYTES = 256 * 1024
MIN_TOKEN_LENGTH = 16
MAX_SESSIONS = 1000
SESSION_TTL_SECONDS = 12 * 60 * 60
#: Default cap on concurrently executing request-handler threads.
MAX_HANDLER_THREADS = 32
#: Failed logins per IP allowed before exponential delay kicks in.
LOGIN_MAX_FAILURES = 5
#: First throttling delay; doubles per further failure, capped below.
LOGIN_DELAY_BASE_SECONDS = 0.1
LOGIN_DELAY_MAX_SECONDS = 2.0
_LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60
_MAX_LOGIN_FAILURE_IPS = 10_000
_SESSION_COOKIE = "bd_session"
_MAX_ROWS = 500
_WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_MESSAGES = {
    "booked": "Booking created.",
    "cancelled": "Booking cancelled.",
    "cancelled_promoted": (
        "Booking cancelled; a waitlist entry was booked into the freed slot."
    ),
    "completed": "Booking marked completed.",
    "no_show": "Booking marked as no-show.",
    "waitlist_joined": "Added to the waitlist.",
    "waitlist_cancelled": "Waitlist entry cancelled.",
    "customer_added": "Customer added.",
    "service_added": "Service added.",
    "resource_added": "Resource added.",
    "done": "Done.",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _money(cents: Any) -> str:
    """Format integer cents as a plain decimal string, e.g. ``123.45``."""
    try:
        value = int(cents)
    except (TypeError, ValueError):
        return "-"
    sign = "-" if value < 0 else ""
    value = abs(value)
    return f"{sign}{value // 100}.{value % 100:02d}"


def _today() -> str:
    return date.today().isoformat()


def _int_field(
    form: dict,
    name: str,
    default: Optional[int] = None,
    minimum: Optional[int] = None,
    maximum: Optional[int] = None,
) -> int:
    raw = (form.get(name) or "").strip()
    if not raw:
        if default is not None:
            return default
        raise ValidationError(f"{name} is required")
    if not re.fullmatch(r"[+-]?\d+", raw) or len(raw.lstrip("+-")) > 10:
        raise ValidationError(f"{name} must be a whole number")
    value = int(raw)
    if minimum is not None and value < minimum:
        raise ValidationError(f"{name} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{name} must be at most {maximum}")
    return value


def _optional_int_field(form: dict, name: str) -> Optional[int]:
    if not (form.get(name) or "").strip():
        return None
    return _int_field(form, name)


def _id_field(form: dict, *names: str) -> int:
    for name in names:
        if (form.get(name) or "").strip():
            return _int_field(form, name, minimum=1, maximum=2_147_483_647)
    raise ValidationError(f"{names[0]} is required")


def _text_field(
    form: dict, name: str, maximum: int, *, required: bool = False
) -> str:
    value = (form.get(name) or "").strip()
    if required and not value:
        raise ValidationError(f"{name} is required")
    if len(value) > maximum:
        raise ValidationError(f"{name} must be at most {maximum} characters")
    if "\x00" in value:
        raise ValidationError(f"{name} must not contain NUL characters")
    return value


def _date_value(raw: str, field: str) -> str:
    try:
        return validate_date(raw.strip())
    except BookDeskError:
        raise ValidationError(f"{field} must be a date as YYYY-MM-DD") from None


def _date_field(form: dict, name: str = "date") -> str:
    raw = (form.get(name) or "").strip()
    if not raw:
        raise ValidationError(f"{name} is required")
    return _date_value(raw, name)


def _time_field(form: dict, time_name: str, minute_name: str) -> int:
    """Accept a strict ``HH:MM`` field or a minutes-since-midnight field."""
    raw_time = (form.get(time_name) or "").strip()
    if raw_time:
        try:
            return parse_time(raw_time)
        except BookDeskError:
            raise ValidationError(
                f"{time_name} must be a time as HH:MM"
            ) from None
    return _int_field(form, minute_name, minimum=0, maximum=1440)


def _query_value(query: dict, *names: str) -> str:
    for name in names:
        values = query.get(name)
        if values:
            return values[0]
    return ""


def _resolve_service(service: Any) -> tuple[Any, Any]:
    """Return ``(service, store)`` for a BookDeskService (or bare store)."""
    store = getattr(service, "store", None)
    if store is None:
        store = getattr(service, "_store", None)
    if store is not None and hasattr(store, "list_customers"):
        return service, store
    if hasattr(service, "list_customers") and hasattr(service, "list_bookings"):
        # A bare Store was passed; wrap it in the service layer.
        from .services import BookDeskService

        return BookDeskService(service), service
    raise ValidationError("service must be a BookDeskService")


def _create_via(service: Any, store: Any, service_name: str,
                store_name: str, fields: dict) -> Any:
    """Call the service create wrapper when its signature matches the
    contract field names, otherwise the equally-validated store method."""
    fn = getattr(service, service_name, None)
    if callable(fn):
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        accepts_kwargs = any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        if accepts_kwargs or set(fields) <= set(params):
            return fn(**fields)
    return getattr(store, store_name)(**fields)


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------

_CSS = """
:root{color-scheme:light}
*{box-sizing:border-box}body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;
margin:0;background:#f4f6f8;color:#17202a;line-height:1.45}
header{background:#1e3a5f;color:#fff;padding:.7rem 1rem;display:flex;flex-wrap:wrap;
gap:.6rem 1rem;align-items:center}header .brand{font-weight:700;font-size:1.1rem}
nav{display:flex;flex-wrap:wrap;gap:.4rem}nav a{color:#bfdbfe;text-decoration:none;
padding:.25rem .6rem;border-radius:.4rem}nav a:hover{background:#2563eb;color:#fff}
header form{margin-inline-start:auto}main{max-width:1180px;margin:0 auto;padding:1rem}
h1{font-size:1.4rem;margin:.2rem 0 1rem}h2{font-size:1.1rem;margin:1.2rem 0 .5rem}
table{border-collapse:collapse;width:100%;background:#fff;margin:.5rem 0 1rem}
th,td{border:1px solid #d5dbe1;padding:.4rem .55rem;text-align:start;vertical-align:top}
th{background:#e8eef2}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));
gap:.8rem}.card{background:#fff;border:1px solid #d5dbe1;border-radius:.6rem;padding:.9rem}
.card .num{font-size:1.7rem;font-weight:700}.card .label{color:#52616e}
form.inline{display:inline}label{display:block;margin:.5rem 0 .2rem;font-weight:600}
input,select,textarea{padding:.45rem .55rem;border:1px solid #aeb9c2;border-radius:.4rem;
font:inherit;max-width:100%}button{background:#2563eb;color:#fff;border:0;border-radius:.4rem;
padding:.45rem .9rem;font:inherit;cursor:pointer}button.secondary{background:#52616e}
button.danger{background:#991b1b}.panel{background:#fff;border:1px solid #d5dbe1;
border-radius:.6rem;padding:1rem;margin:1rem 0}.error{background:#fee2e2;border:1px solid #fca5a5;
padding:.7rem 1rem;border-radius:.5rem;margin:0 0 1rem}.ok{background:#dcfce7;
border:1px solid #86efac;padding:.7rem 1rem;border-radius:.5rem;margin:0 0 1rem}
.badge{display:inline-block;padding:.05rem .45rem;border-radius:1rem;background:#e8eef2;
font-size:.85em}.muted{color:#52616e}.login{max-width:360px;margin:8vh auto}
.row{display:flex;flex-wrap:wrap;gap:.6rem;align-items:end}.row>div{flex:0 1 auto}
"""


def _layout(title: str, body: str, csrf: str = "", msg: str = "",
            error: str = "", authed: bool = True) -> str:
    nav = ""
    if authed:
        links = [("/", "Dashboard"), ("/bookings", "Bookings"),
                 ("/customers", "Customers"), ("/services", "Services"),
                 ("/resources", "Resources"), ("/waitlist", "Waitlist"),
                 ("/reports", "Reports")]
        nav = "<nav>" + "".join(
            f'<a href="{href}">{label}</a>' for href, label in links) + "</nav>"
        nav += (
            '<form method="post" action="/logout">'
            f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
            '<button type="submit" class="secondary">Log out</button></form>'
        )
    banner = ""
    if error:
        banner += f'<div class="error" role="alert">{_e(error)}</div>'
    if msg in _MESSAGES:
        banner += f'<div class="ok">{_e(_MESSAGES[msg])}</div>'
    return (
        "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, "
        "initial-scale=1\">"
        f"<title>{_e(title)} - BookDesk Pro</title>"
        f"<style>{_CSS}</style></head><body>"
        f'<header><span class="brand">BookDesk Pro</span>{nav}</header>'
        f"<main>{banner}{body}</main></body></html>"
    )


def _csrf_field(csrf: str) -> str:
    return f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'


def _options(items: list, label) -> str:
    return "".join(
        f'<option value="{_e(item.id)}">{_e(label(item))}</option>'
        for item in items
    )


def _name_map(items: list) -> dict:
    return {item.id: item.name for item in items}


def _capped(items: list) -> tuple[list, str]:
    if len(items) > _MAX_ROWS:
        return items[:_MAX_ROWS], (
            f'<p class="muted">Showing {_MAX_ROWS} of {len(items)} rows.</p>'
        )
    return items, ""


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def _page_dashboard(service: Any, store: Any, csrf: str) -> str:
    today = _today()
    stats = service.dashboard(today)
    counts = stats.get("counts") or stats
    try:
        no_show_pct = f"{float(stats.get('no_show_rate') or 0.0) * 100:.1f}%"
    except (TypeError, ValueError):
        no_show_pct = "-"
    cards = [
        (counts.get("customers", "-"), "Customers"),
        (counts.get("services", "-"), "Services"),
        (counts.get("resources", "-"), "Resources"),
        (stats.get("bookings_today", "-"), "Bookings today"),
        (stats.get("upcoming_7d", "-"), "Bookings, next 7 days"),
        (stats.get("waitlist_waiting", counts.get("waitlist_waiting", "-")),
         "Waiting on waitlist"),
        (_money(stats.get("revenue_completed_cents", 0)),
         "Completed revenue (all time)"),
        (no_show_pct, "No-show rate"),
    ]
    body = f"<h1>Dashboard - {_e(today)}</h1>"
    body += '<div class="cards">' + "".join(
        f'<div class="card"><div class="num">{_e(num)}</div>'
        f'<div class="label">{_e(label)}</div></div>'
        for num, label in cards
    ) + "</div>"
    body += _bookings_table(store, csrf, store.list_bookings(date=today),
                            heading="Today's bookings")
    body += '<p><a href="/bookings">Open bookings</a> to book a new '
    body += "appointment.</p>"
    return body


def _bookings_table(store: Any, csrf: str, bookings: list,
                    heading: str = "Bookings") -> str:
    customers = _name_map(store.list_customers())
    services = _name_map(store.list_services())
    resources = _name_map(store.list_resources())
    bookings, note = _capped(list(bookings))
    body = f"<h2>{_e(heading)}</h2>{note}"
    if not bookings:
        return body + "<p>No bookings.</p>"
    body += (
        "<table><tr><th>ID</th><th>Date</th><th>Time</th><th>Customer</th>"
        "<th>Service</th><th>Resource</th><th>Status</th><th>Price</th>"
        "<th>Notes</th><th>Actions</th></tr>"
    )
    for booking in bookings:
        actions = "-"
        if booking.status == "confirmed":
            forms = []
            for action, label, css in (
                ("complete", "Complete", ""),
                ("no-show", "No-show", "secondary"),
                ("cancel", "Cancel", "danger"),
            ):
                forms.append(
                    f'<form class="inline" method="post" '
                    f'action="/bookings/{action}">{_csrf_field(csrf)}'
                    f'<input type="hidden" name="booking_id" '
                    f'value="{_e(booking.id)}">'
                    f'<button type="submit" class="{css}">{label}</button>'
                    f"</form>"
                )
            actions = " ".join(forms)
        body += (
            f"<tr><td>{_e(booking.id)}</td><td>{_e(booking.date)}</td>"
            f"<td>{_e(format_minutes(booking.start_minute))}-"
            f"{_e(format_minutes(booking.end_minute))}</td>"
            f"<td>{_e(customers.get(booking.customer_id, booking.customer_id))}</td>"
            f"<td>{_e(services.get(booking.service_id, booking.service_id))}</td>"
            f"<td>{_e(resources.get(booking.resource_id, booking.resource_id))}</td>"
            f'<td><span class="badge">{_e(booking.status)}</span></td>'
            f"<td>{_e(_money(booking.price_cents))}</td>"
            f"<td>{_e(booking.notes)}</td><td>{actions}</td></tr>"
        )
    return body + "</table>"


def _page_bookings(service: Any, store: Any, csrf: str, query: dict) -> str:
    raw_date = _query_value(query, "date")
    day = _date_value(raw_date, "date") if raw_date else _today()
    parsed = date.fromisoformat(day)
    links = []
    if parsed > date(2000, 1, 1):
        prev_day = (parsed - timedelta(days=1)).isoformat()
        links.append(f'<a href="/bookings?date={prev_day}">Previous day</a>')
    if parsed < date(2100, 12, 31):
        next_day = (parsed + timedelta(days=1)).isoformat()
        links.append(f'<a href="/bookings?date={next_day}">Next day</a>')
    body = f"<h1>Bookings - {_e(day)}</h1>"
    body += (
        '<form method="get" action="/bookings"><div class="row">'
        f'<div><label for="date">Date</label>'
        f'<input id="date" name="date" type="date" value="{_e(day)}" '
        f"required></div>"
        "<div><button type=\"submit\">Show</button></div>"
        f"<div>{' | '.join(links)}</div></div></form>"
    )
    body += _bookings_table(store, csrf, store.list_bookings(date=day),
                            heading=f"Bookings on {day}")
    customers = store.list_customers()
    services = [s for s in store.list_services() if s.active]
    resources = [r for r in store.list_resources() if r.active]
    if customers and services and resources:
        body += f"""
<div class="panel"><h2>New booking</h2>
<form method="post" action="/bookings/book">{_csrf_field(csrf)}
<div class="row">
<div><label for="customer_id">Customer</label>
<select id="customer_id" name="customer_id">{_options(customers, lambda c: c.name)}</select></div>
<div><label for="service_id">Service</label>
<select id="service_id" name="service_id">{_options(services, lambda s: f"{s.name} ({s.duration_minutes} min)")}</select></div>
<div><label for="resource_id">Resource</label>
<select id="resource_id" name="resource_id">{_options(resources, lambda r: r.name)}</select></div>
<div><label for="book_date">Date</label>
<input id="book_date" name="date" type="date" value="{_e(day)}" required></div>
<div><label for="start_time">Start (HH:MM)</label>
<input id="start_time" name="start_time" type="time" value="09:00" required></div>
<div><label for="notes">Notes</label>
<input id="notes" name="notes" maxlength="500"></div>
<div><button type="submit">Book</button></div>
</div></form></div>"""
    else:
        body += (
            "<p>Add at least one customer, one active service, and one "
            "active resource before booking.</p>"
        )
    return body


def _page_customers(service: Any, store: Any, csrf: str) -> str:
    customers, note = _capped(store.list_customers())
    body = f"<h1>Customers</h1>{note}"
    if customers:
        body += (
            "<table><tr><th>ID</th><th>Name</th><th>Email</th><th>Phone</th>"
            "<th>Notes</th></tr>"
        )
        for customer in customers:
            body += (
                f"<tr><td>{_e(customer.id)}</td><td>{_e(customer.name)}</td>"
                f"<td>{_e(customer.email)}</td><td>{_e(customer.phone)}</td>"
                f"<td>{_e(customer.notes)}</td></tr>"
            )
        body += "</table>"
    else:
        body += "<p>No customers yet. Add the first one below.</p>"
    body += f"""
<div class="panel"><h2>Add customer</h2>
<form method="post" action="/customers/create">{_csrf_field(csrf)}
<div class="row">
<div><label for="name">Name</label>
<input id="name" name="name" required maxlength="120"></div>
<div><label for="email">Email</label>
<input id="email" name="email" type="email" maxlength="254"></div>
<div><label for="phone">Phone</label>
<input id="phone" name="phone" maxlength="32"></div>
<div><label for="notes">Notes</label>
<input id="notes" name="notes" maxlength="500"></div>
<div><button type="submit">Add customer</button></div>
</div></form></div>"""
    return body


def _page_services(service: Any, store: Any, csrf: str) -> str:
    services, note = _capped(store.list_services())
    body = f"<h1>Services</h1>{note}"
    if services:
        body += (
            "<table><tr><th>ID</th><th>Name</th><th>Duration</th>"
            "<th>Price</th><th>Buffer</th><th>Deposit</th><th>Active</th></tr>"
        )
        for item in services:
            body += (
                f"<tr><td>{_e(item.id)}</td><td>{_e(item.name)}</td>"
                f"<td>{_e(item.duration_minutes)} min</td>"
                f"<td>{_e(_money(item.price_cents))}</td>"
                f"<td>{_e(item.buffer_minutes)} min</td>"
                f"<td>{_e(_money(item.deposit_cents))}</td>"
                f"<td>{'yes' if item.active else 'no'}</td></tr>"
            )
        body += "</table>"
    else:
        body += "<p>No services yet. Add the first one below.</p>"
    body += f"""
<div class="panel"><h2>Add service</h2>
<form method="post" action="/services/create">{_csrf_field(csrf)}
<div class="row">
<div><label for="name">Name</label>
<input id="name" name="name" required maxlength="120"></div>
<div><label for="duration_minutes">Duration (minutes)</label>
<input id="duration_minutes" name="duration_minutes" type="number"
 min="5" max="480" value="60" required></div>
<div><label for="price_cents">Price (cents)</label>
<input id="price_cents" name="price_cents" type="number" min="0"
 value="5000" required></div>
<div><label for="buffer_minutes">Buffer (minutes)</label>
<input id="buffer_minutes" name="buffer_minutes" type="number"
 min="0" max="120" value="0"></div>
<div><label for="deposit_cents">Deposit (cents)</label>
<input id="deposit_cents" name="deposit_cents" type="number" min="0"
 value="0"></div>
<div><button type="submit">Add service</button></div>
</div></form></div>"""
    return body


def _page_resources(service: Any, store: Any, csrf: str) -> str:
    resources, note = _capped(store.list_resources())
    hours_by_resource: dict[int, list] = {}
    for hours in store.list_working_hours():
        hours_by_resource.setdefault(hours.resource_id, []).append(hours)
    body = f"<h1>Resources</h1>{note}"
    if resources:
        body += (
            "<table><tr><th>ID</th><th>Name</th><th>Kind</th><th>Active</th>"
            "<th>Working hours</th></tr>"
        )
        for resource in resources:
            entries = sorted(hours_by_resource.get(resource.id, []),
                             key=lambda h: h.weekday)
            hours_text = ", ".join(
                f"{_WEEKDAYS[h.weekday]} "
                f"{format_minutes(h.start_minute)}-"
                f"{format_minutes(h.end_minute)}"
                for h in entries
                if 0 <= h.weekday <= 6
            ) or "-"
            body += (
                f"<tr><td>{_e(resource.id)}</td><td>{_e(resource.name)}</td>"
                f"<td>{_e(resource.kind)}</td>"
                f"<td>{'yes' if resource.active else 'no'}</td>"
                f"<td>{_e(hours_text)}</td></tr>"
            )
        body += "</table>"
    else:
        body += "<p>No resources yet. Add the first one below.</p>"
    body += f"""
<div class="panel"><h2>Add resource</h2>
<form method="post" action="/resources/create">{_csrf_field(csrf)}
<div class="row">
<div><label for="name">Name</label>
<input id="name" name="name" required maxlength="120"></div>
<div><label for="kind">Kind</label>
<select id="kind" name="kind">
<option value="staff">staff</option>
<option value="room">room</option>
<option value="equipment">equipment</option>
</select></div>
<div><button type="submit">Add resource</button></div>
</div></form></div>"""
    return body


def _page_waitlist(service: Any, store: Any, csrf: str) -> str:
    customers = _name_map(store.list_customers())
    services = _name_map(store.list_services())
    resources = _name_map(store.list_resources())
    entries, note = _capped(store.list_waitlist())
    body = f"<h1>Waitlist</h1>{note}"
    if entries:
        body += (
            "<table><tr><th>ID</th><th>Customer</th><th>Service</th>"
            "<th>Resource</th><th>Date</th><th>Window</th><th>Status</th>"
            "<th>Actions</th></tr>"
        )
        for entry in entries:
            actions = "-"
            if entry.status == "waiting":
                actions = (
                    '<form class="inline" method="post" '
                    f'action="/waitlist/cancel">{_csrf_field(csrf)}'
                    f'<input type="hidden" name="entry_id" '
                    f'value="{_e(entry.id)}">'
                    '<button type="submit" class="danger">Cancel</button>'
                    "</form>"
                )
            resource_name = (
                "any" if entry.resource_id is None
                else resources.get(entry.resource_id, entry.resource_id)
            )
            body += (
                f"<tr><td>{_e(entry.id)}</td>"
                f"<td>{_e(customers.get(entry.customer_id, entry.customer_id))}</td>"
                f"<td>{_e(services.get(entry.service_id, entry.service_id))}</td>"
                f"<td>{_e(resource_name)}</td><td>{_e(entry.date)}</td>"
                f"<td>{_e(format_minutes(entry.earliest_minute))}-"
                f"{_e(format_minutes(entry.latest_minute))}</td>"
                f'<td><span class="badge">{_e(entry.status)}</span></td>'
                f"<td>{actions}</td></tr>"
            )
        body += "</table>"
    else:
        body += "<p>The waitlist is empty.</p>"
    customer_list = store.list_customers()
    service_list = [s for s in store.list_services() if s.active]
    resource_list = [r for r in store.list_resources() if r.active]
    if customer_list and service_list:
        body += f"""
<div class="panel"><h2>Join waitlist</h2>
<form method="post" action="/waitlist/join">{_csrf_field(csrf)}
<div class="row">
<div><label for="customer_id">Customer</label>
<select id="customer_id" name="customer_id">{_options(customer_list, lambda c: c.name)}</select></div>
<div><label for="service_id">Service</label>
<select id="service_id" name="service_id">{_options(service_list, lambda s: s.name)}</select></div>
<div><label for="resource_id">Resource</label>
<select id="resource_id" name="resource_id"><option value="">any</option>
{_options(resource_list, lambda r: r.name)}</select></div>
<div><label for="date">Date</label>
<input id="date" name="date" type="date" value="{_e(_today())}" required></div>
<div><label for="earliest_time">Earliest (HH:MM)</label>
<input id="earliest_time" name="earliest_time" type="time" value="09:00" required></div>
<div><label for="latest_time">Latest (HH:MM)</label>
<input id="latest_time" name="latest_time" type="time" value="17:00" required></div>
<div><button type="submit">Join waitlist</button></div>
</div></form></div>"""
    else:
        body += "<p>Add a customer and an active service first.</p>"
    return body


def _page_reports(service: Any, store: Any, csrf: str, query: dict) -> str:
    today = date.today()
    raw_from = _query_value(query, "from", "start_date")
    raw_to = _query_value(query, "to", "end_date")
    start = _date_value(raw_from, "from") if raw_from else (
        today - timedelta(days=6)
    ).isoformat()
    end = _date_value(raw_to, "to") if raw_to else today.isoformat()
    if end < start:
        raise ValidationError("'to' must not be before 'from'")
    span = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if span > 366:
        raise ValidationError("report range must be at most 366 days")
    body = f"""
<h1>Reports</h1>
<form method="get" action="/reports"><div class="row">
<div><label for="from">From</label>
<input id="from" name="from" type="date" value="{_e(start)}" required></div>
<div><label for="to">To</label>
<input id="to" name="to" type="date" value="{_e(end)}" required></div>
<div><button type="submit">Run report</button></div>
</div></form>"""
    stats = service.dashboard(_today())
    body += (
        "<h2>Summary</h2><table>"
        f"<tr><th>Completed revenue (all time)</th>"
        f"<td>{_e(_money(stats.get('revenue_completed_cents', 0)))}</td></tr>"
        f"<tr><th>Bookings today</th>"
        f"<td>{_e(stats.get('bookings_today', '-'))}</td></tr>"
        f"<tr><th>Bookings, next 7 days</th>"
        f"<td>{_e(stats.get('upcoming_7d', '-'))}</td></tr>"
        f"<tr><th>Waiting on waitlist</th>"
        f"<td>{_e(stats.get('waitlist_waiting', '-'))}</td></tr></table>"
    )
    rows = service.utilization(start, end)
    body += f"<h2>Utilization {_e(start)} to {_e(end)}</h2>"
    if not rows:
        body += "<p>No resources yet.</p>"
        return body
    body += (
        "<table><tr><th>Resource</th><th>Working minutes</th>"
        "<th>Booked minutes</th><th>Utilization</th><th>Revenue</th>"
        "<th>Bookings</th></tr>"
    )
    for row in rows:
        try:
            pct = f"{float(row.get('utilization') or 0.0) * 100:.1f}%"
        except (TypeError, ValueError):
            pct = "-"
        body += (
            f"<tr><td>{_e(row.get('name', row.get('resource_id', '-')))}</td>"
            f"<td>{_e(row.get('working_minutes', '-'))}</td>"
            f"<td>{_e(row.get('booked_minutes', '-'))}</td>"
            f"<td>{_e(pct)}</td>"
            f"<td>{_e(_money(row.get('revenue_cents', 0)))}</td>"
            f"<td>{_e(row.get('bookings', '-'))}</td></tr>"
        )
    return body + "</table>"


def _page_login(csrf: str) -> str:
    return f"""
<div class="login panel"><h1>Log in</h1>
<p class="muted">Enter the BookDesk Pro access token.</p>
<form method="post" action="/login">{_csrf_field(csrf)}
<label for="token">Access token</label>
<input id="token" name="token" type="password"
 autocomplete="current-password" required>
<p><button type="submit">Log in</button></p>
</form></div>"""


def _page_logout(csrf: str) -> str:
    return f"""
<div class="login panel"><h1>Log out</h1>
<p class="muted">End this session?</p>
<form method="post" action="/logout">{_csrf_field(csrf)}
<p><button type="submit">Log out</button></p>
</form></div>"""


# ---------------------------------------------------------------------------
# POST actions
# ---------------------------------------------------------------------------

def _action_book(service: Any, store: Any, form: dict) -> str:
    day = _date_field(form)
    service.book(
        _id_field(form, "customer_id"),
        _id_field(form, "service_id"),
        _id_field(form, "resource_id"),
        day,
        _time_field(form, "start_time", "start_minute"),
        notes=_text_field(form, "notes", 500),
    )
    return f"/bookings?date={day}&msg=booked"


def _action_cancel(service: Any, store: Any, form: dict) -> str:
    _cancelled, promoted = service.cancel(_id_field(form, "booking_id", "id"))
    msg = "cancelled_promoted" if promoted is not None else "cancelled"
    return f"/bookings?msg={msg}"


def _action_complete(service: Any, store: Any, form: dict) -> str:
    service.complete(_id_field(form, "booking_id", "id"))
    return "/bookings?msg=completed"


def _action_no_show(service: Any, store: Any, form: dict) -> str:
    fee = _optional_int_field(form, "fee_cents")
    if fee is not None and not 0 <= fee <= 100_000_000:
        raise ValidationError("fee_cents is out of range")
    service.no_show(_id_field(form, "booking_id", "id"), fee_cents=fee)
    return "/bookings?msg=no_show"


def _action_waitlist_join(service: Any, store: Any, form: dict) -> str:
    resource_id = _optional_int_field(form, "resource_id")
    if resource_id is not None and resource_id < 1:
        raise ValidationError("resource_id must be positive")
    service.join_waitlist(
        _id_field(form, "customer_id"),
        _id_field(form, "service_id"),
        _date_field(form),
        _time_field(form, "earliest_time", "earliest_minute"),
        _time_field(form, "latest_time", "latest_minute"),
        resource_id=resource_id,
    )
    return "/waitlist?msg=waitlist_joined"


def _action_waitlist_cancel(service: Any, store: Any, form: dict) -> str:
    service.cancel_waitlist(
        _id_field(form, "entry_id", "waitlist_id", "id")
    )
    return "/waitlist?msg=waitlist_cancelled"


def _action_customer_create(service: Any, store: Any, form: dict) -> str:
    _create_via(service, store, "create_customer", "add_customer", {
        "name": _text_field(form, "name", 120, required=True),
        "email": _text_field(form, "email", 254),
        "phone": _text_field(form, "phone", 32),
        "notes": _text_field(form, "notes", 500),
    })
    return "/customers?msg=customer_added"


def _action_service_create(service: Any, store: Any, form: dict) -> str:
    _create_via(service, store, "create_service", "add_service", {
        "name": _text_field(form, "name", 120, required=True),
        "duration_minutes": _int_field(
            form, "duration_minutes", minimum=5, maximum=480),
        "price_cents": _int_field(
            form, "price_cents", minimum=0, maximum=100_000_000),
        "buffer_minutes": _int_field(
            form, "buffer_minutes", default=0, minimum=0, maximum=120),
        "deposit_cents": _int_field(
            form, "deposit_cents", default=0, minimum=0,
            maximum=100_000_000),
    })
    return "/services?msg=service_added"


def _action_resource_create(service: Any, store: Any, form: dict) -> str:
    kind = _text_field(form, "kind", 20) or "staff"
    if kind not in ("staff", "room", "equipment"):
        raise ValidationError("kind must be staff, room, or equipment")
    _create_via(service, store, "create_resource", "add_resource", {
        "name": _text_field(form, "name", 120, required=True),
        "kind": kind,
    })
    return "/resources?msg=resource_added"


_POST_ROUTES = {
    "/bookings/book": _action_book,
    "/bookings": _action_book,
    "/bookings/cancel": _action_cancel,
    "/bookings/complete": _action_complete,
    "/bookings/no-show": _action_no_show,
    "/bookings/no_show": _action_no_show,
    "/waitlist/join": _action_waitlist_join,
    "/waitlist": _action_waitlist_join,
    "/waitlist/cancel": _action_waitlist_cancel,
    "/customers/create": _action_customer_create,
    "/customers": _action_customer_create,
    "/services/create": _action_service_create,
    "/services": _action_service_create,
    "/resources/create": _action_resource_create,
    "/resources": _action_resource_create,
}


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

def _normalize_host(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or any(c in value for c in " \t/@\\"):
        return None
    try:
        host = urlsplit("//" + value).hostname
    except ValueError:
        return None
    if not host:
        return None
    return host.rstrip(".").lower()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, service, store, token_bytes,
                 allowed_hosts, *, secure_cookies=False,
                 max_handler_threads=MAX_HANDLER_THREADS,
                 handler_wait_seconds=0.5,
                 login_max_failures=LOGIN_MAX_FAILURES,
                 login_delay_base_seconds=LOGIN_DELAY_BASE_SECONDS,
                 login_delay_max_seconds=LOGIN_DELAY_MAX_SECONDS):
        super().__init__(address, handler)
        self.service = service
        self.store = store
        self.token_bytes = token_bytes
        self.allowed_hosts = allowed_hosts
        self.secure_cookies = bool(secure_cookies)
        self.max_handler_threads = max_handler_threads
        self.handler_wait_seconds = handler_wait_seconds
        self.login_max_failures = login_max_failures
        self.login_delay_base_seconds = login_delay_base_seconds
        self.login_delay_max_seconds = login_delay_max_seconds
        # Cap concurrent handler threads: the semaphore is acquired
        # before a thread is spawned (see process_request), so the
        # thread count itself -- not just the work -- stays bounded.
        self._handler_semaphore = threading.BoundedSemaphore(
            max_handler_threads
        )
        # Separate random secret for CSRF derivation: knowing a CSRF
        # token must not let an attacker test auth-token guesses offline.
        self.csrf_secret = secrets.token_bytes(32)
        # session_id -> expiry (monotonic); insertion order = age order.
        self.sessions: dict = {}
        # client_ip -> [failure_count, last_failure_monotonic]
        self.login_failures: dict = {}
        self.lock = threading.RLock()

    # -- bounded handler threads -------------------------------------------
    def process_request(self, request, client_address):
        if not self._handler_semaphore.acquire(
            timeout=self.handler_wait_seconds
        ):
            self._reject_busy(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._handler_semaphore.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._handler_semaphore.release()

    @staticmethod
    def _reject_busy(request) -> None:
        """Answer 503 (with security headers) without spawning a thread."""
        body = (
            "<!DOCTYPE html><html lang=\"en\"><head>"
            "<meta charset=\"utf-8\"><title>503 - BookDesk Pro</title>"
            "</head><body><h1>503</h1>"
            "<p>Server busy. Please try again shortly.</p>"
            "</body></html>"
        ).encode("utf-8")
        response = (
            "HTTP/1.1 503 Service Unavailable\r\n"
            "Server: BookDeskPro\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Content-Security-Policy: default-src 'none'; "
            "style-src 'unsafe-inline'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "X-Frame-Options: DENY\r\n"
            "Referrer-Policy: no-referrer\r\n"
            "Cache-Control: no-store\r\n"
            "Retry-After: 1\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + body
        try:
            request.settimeout(0.2)
            # Drain the already-sent request headers (bounded) so
            # closing the socket does not RST the 503 response away.
            drained = b""
            try:
                while b"\r\n\r\n" not in drained and len(drained) < 16384:
                    chunk = request.recv(4096)
                    if not chunk:
                        break
                    drained += chunk
            except OSError:
                pass
            request.sendall(response)
            try:
                request.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        except OSError:
            pass
        finally:
            try:
                request.close()
            except OSError:
                pass

    # -- login throttling ----------------------------------------------------
    def auth_failure_delay(self, client_ip: str) -> float:
        """Delay to apply before the next auth attempt from this IP.

        Zero within the failure budget; then exponential
        (base, 2*base, 4*base, ...) capped at the configured maximum.
        Stale failure records (older than the window) are forgotten.
        """
        now = time.monotonic()
        with self.lock:
            entry = self.login_failures.get(client_ip)
            if entry is None:
                return 0.0
            count, last = entry
            if now - last > _LOGIN_FAILURE_WINDOW_SECONDS:
                del self.login_failures[client_ip]
                return 0.0
            if count < self.login_max_failures:
                return 0.0
            exponent = min(count - self.login_max_failures, 30)
            return min(
                self.login_delay_base_seconds * (2 ** exponent),
                self.login_delay_max_seconds,
            )

    def record_auth_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        with self.lock:
            entry = self.login_failures.pop(client_ip, None)
            if entry is None or now - entry[1] > _LOGIN_FAILURE_WINDOW_SECONDS:
                count = 1
            else:
                count = entry[0] + 1
            while len(self.login_failures) >= _MAX_LOGIN_FAILURE_IPS:
                self.login_failures.pop(next(iter(self.login_failures)))
            self.login_failures[client_ip] = [count, now]

    def reset_auth_failures(self, client_ip: str) -> None:
        with self.lock:
            self.login_failures.pop(client_ip, None)

    # -- sessions --------------------------------------------------------------
    def add_session(self, session_id: str) -> None:
        """Register a cookie session, pruning expired/over-cap entries."""
        now = time.monotonic()
        with self.lock:
            expired = [sid for sid, exp in self.sessions.items()
                       if exp <= now]
            for sid in expired:
                del self.sessions[sid]
            self.sessions.pop(session_id, None)
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[session_id] = now + SESSION_TTL_SECONDS

    def session_valid(self, session_id: Optional[str]) -> bool:
        if not session_id:
            return False
        with self.lock:
            expiry = self.sessions.get(session_id)
            if expiry is None:
                return False
            if expiry <= time.monotonic():
                del self.sessions[session_id]
                return False
            return True

    def discard_session(self, session_id: Optional[str]) -> None:
        if session_id:
            with self.lock:
                self.sessions.pop(session_id, None)


class _Server6(_Server):
    address_family = socket.AF_INET6


class _Handler(BaseHTTPRequestHandler):
    server_version = "BookDeskPro"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30  # socket timeout: slow connections cannot hang forever

    # -- plumbing ---------------------------------------------------------
    def log_message(self, format, *args):
        # Never log request lines: URLs must not end up in logs.
        pass

    def _send_security_headers(self) -> None:
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "form-action 'self'; base-uri 'none'; "
            "frame-ancestors 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")

    def send_error(self, code, message=None, explain=None):
        """Plain error response with security headers, no detail leak.

        Overrides the stdlib version (used for unknown methods and
        malformed request lines) so those responses also carry the
        security headers, never echo the request, and show no version
        banner beyond the generic server name.
        """
        self.close_connection = True
        reason = self.responses.get(code, ("Error",))[0]
        body = _layout(
            "Error", f"<h1>{code}</h1><p>{_e(reason)}.</p>", authed=False
        )
        payload = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self._send_security_headers()
            if code == 405:
                self.send_header("Allow", "GET, POST")
            self.send_header("Connection", "close")
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _client_ip(self) -> str:
        try:
            return str(self.client_address[0])
        except (AttributeError, IndexError, TypeError):
            return "unknown"

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_HEAD(self):
        self._handle("HEAD")

    def do_OPTIONS(self):
        self._handle("OPTIONS")

    def do_TRACE(self):
        self._handle("TRACE")

    def _send(self, status: int, body: str,
              extra_headers: Optional[dict] = None) -> None:
        payload = body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self._send_security_headers()
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _error_page(self, status: int, message: str,
                    extra_headers: Optional[dict] = None) -> None:
        # Early errors may leave an unread request body; do not let it
        # poison the next request on a keep-alive connection.
        self.close_connection = True
        body = _layout("Error", f"<h1>{status}</h1><p>{_e(message)}</p>",
                       authed=False)
        self._send(status, body, extra_headers)

    def _redirect(self, location: str,
                  extra_headers: Optional[dict] = None) -> None:
        headers = {"Location": location}
        headers.update(extra_headers or {})
        self._send(
            303,
            f'<p>Redirecting to <a href="{_e(location)}">'
            f"{_e(location)}</a>.</p>",
            headers,
        )

    def _cookie_header(self, session_id: str, clear: bool = False) -> str:
        value = "" if clear else session_id
        cookie = (
            f"{_SESSION_COOKIE}={value}; HttpOnly; SameSite=Strict; Path=/"
        )
        # Max-Age matches the server-side 12-hour session lifetime
        # (0 when clearing on logout).  Secure is opt-in via
        # --secure-cookies for TLS-proxy deployments; it would break
        # plain-HTTP local use, so it is off by default.
        cookie += f"; Max-Age={0 if clear else SESSION_TTL_SECONDS}"
        if getattr(self.server, "secure_cookies", False):
            cookie += "; Secure"
        return cookie

    def _session_id_from_cookie(self) -> Optional[str]:
        header = self.headers.get("Cookie") or ""
        for part in header.split(";"):
            name, _, value = part.strip().partition("=")
            if name == _SESSION_COOKIE and re.fullmatch(
                r"[A-Za-z0-9_-]{16,128}", value.strip()
            ):
                return value.strip()
        return None

    def _csrf_for(self, label: Optional[str]) -> str:
        if not label:
            return ""
        return hmac.new(
            self.server.csrf_secret,
            b"csrf:" + label.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _csrf_ok(self, form: dict, label: Optional[str]) -> bool:
        expected = self._csrf_for(label)
        supplied = (form.get("csrf_token") or "").encode("utf-8", "replace")
        return bool(expected) and hmac.compare_digest(
            supplied, expected.encode("utf-8")
        )

    # -- main dispatch ------------------------------------------------------
    def _handle(self, method: str) -> None:
        server: _Server = self.server  # type: ignore[assignment]
        try:
            host = _normalize_host(self.headers.get("Host") or "")
            if host is None or host not in server.allowed_hosts:
                self._error_page(403, "This host name is not allowed.")
                return
            if method not in ("GET", "POST"):
                self._error_page(405, "Method not allowed.",
                                 {"Allow": "GET, POST"})
                return
            if len(self.path) > 8192:
                self._error_page(414, "Request target too long.")
                return
            split = urlsplit(self.path)
            path = split.path
            if len(path) > 1:
                path = path.rstrip("/") or "/"
            try:
                query = parse_qs(split.query, keep_blank_values=True,
                                 max_num_fields=50)
            except ValueError:
                self._error_page(400, "Too many query fields.")
                return

            form: dict = {}
            if method == "POST":
                form = self._read_form()
                if form is None:
                    return  # error response already sent

            session_id = self._session_id_from_cookie()
            bearer_ok = False
            auth_header = self.headers.get("Authorization")
            if auth_header is not None:
                delay = server.auth_failure_delay(self._client_ip())
                if delay > 0:
                    time.sleep(delay)  # throttled: see login budget
                scheme, _, credential = auth_header.partition(" ")
                bearer_ok = (
                    scheme.lower() == "bearer"
                    and hmac.compare_digest(
                        credential.strip().encode("utf-8", "replace"),
                        server.token_bytes,
                    )
                )
                if not bearer_ok:
                    server.record_auth_failure(self._client_ip())
                    self._error_page(
                        401, "Invalid access token.",
                        {"WWW-Authenticate": 'Bearer realm="BookDesk Pro"'},
                    )
                    return
                server.reset_auth_failures(self._client_ip())
            cookie_ok = server.session_valid(session_id)
            authenticated = bearer_ok or cookie_ok
            # The CSRF label matches the authority the request rides on:
            # the session id for cookie auth, a fixed label for Bearer.
            csrf_label = session_id if cookie_ok else (
                "bearer" if bearer_ok else None
            )
            csrf = self._csrf_for(csrf_label)

            if path == "/login":
                self._handle_login(method, form, session_id,
                                   authenticated, bearer_ok)
                return
            if not authenticated:
                if method == "GET":
                    self._redirect("/login")
                else:
                    self._error_page(
                        401, "Authentication required.",
                        {"WWW-Authenticate": 'Bearer realm="BookDesk Pro"'},
                    )
                return
            if method == "POST" and not self._csrf_ok(form, csrf_label):
                self._error_page(
                    403,
                    "Missing or invalid CSRF token. "
                    "Reload the page and try again.",
                )
                return

            with server.lock:
                if method == "GET":
                    self._dispatch_get(path, query, csrf)
                else:
                    self._dispatch_post(path, form, session_id)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as exc:  # never leak a traceback to the client
            # Log only the exception type: messages could echo input.
            print(f"bookdesk web: unhandled {type(exc).__name__}",
                  file=sys.stderr)
            try:
                self._error_page(500, "Internal error. Please try again.")
            except Exception:
                self.close_connection = True

    def _read_form(self) -> Optional[dict]:
        if self.headers.get("Transfer-Encoding"):
            self._error_page(400, "Chunked request bodies are not supported.")
            return None
        length_headers = self.headers.get_all("Content-Length") or []
        if len(length_headers) > 1:
            # Duplicate Content-Length is a request-smuggling signal;
            # reject even if the values agree.
            self._error_page(400, "Invalid Content-Length.")
            return None
        if not length_headers:
            length = 0
        else:
            raw_length = length_headers[0].strip()
            # Strict digits only: int() would also accept "+5", "-5",
            # surrounding whitespace and "1_0" underscore forms.
            if not re.fullmatch(r"[0-9]+", raw_length):
                self._error_page(400, "Invalid Content-Length.")
                return None
            if len(raw_length) > 10:
                # Far past the body cap; reject without converting a
                # huge digit string.
                self.close_connection = True
                self._error_page(413, "Request body too large.")
                return None
            length = int(raw_length)
        if length > MAX_BODY_BYTES:
            # Drain a modest overshoot in chunks (never buffering it) so
            # the 413 response is not destroyed by closing a socket with
            # unread data; a huge declared body is cut off immediately.
            if length <= MAX_BODY_BYTES + 1024 * 1024:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            self.close_connection = True
            self._error_page(413, "Request body too large.")
            return None
        if length:
            content_type = (self.headers.get("Content-Type") or "")
            content_type = content_type.split(";")[0].strip().lower()
            if content_type != "application/x-www-form-urlencoded":
                self.close_connection = True
                self._error_page(415, "Unsupported content type.")
                return None
        raw = self.rfile.read(length) if length else b""
        try:
            parsed = parse_qs(
                raw.decode("utf-8", "replace"),
                keep_blank_values=True,
                max_num_fields=100,
            )
        except ValueError:
            self._error_page(400, "Malformed form body.")
            return None
        return {key: values[0] for key, values in parsed.items()}

    def _handle_login(self, method: str, form: dict,
                      session_id: Optional[str], authenticated: bool,
                      bearer_ok: bool) -> None:
        server: _Server = self.server  # type: ignore[assignment]
        if method == "GET":
            if authenticated:
                self._redirect("/")
                return
            headers = {}
            if not session_id:
                # Anonymous pre-login id: only binds the login CSRF
                # token; it is discarded and rotated on login.
                session_id = secrets.token_urlsafe(32)
                headers["Set-Cookie"] = self._cookie_header(session_id)
            self._send(
                200,
                _layout("Log in", _page_login(self._csrf_for(session_id)),
                        authed=False),
                headers,
            )
            return
        # POST /login: CSRF first (login CSRF), then the token itself.
        csrf_label = session_id if session_id else (
            "bearer" if bearer_ok else None
        )
        if not self._csrf_ok(form, csrf_label):
            self._error_page(
                403,
                "Missing or invalid CSRF token. "
                "Reload the login page and try again.",
            )
            return
        delay = server.auth_failure_delay(self._client_ip())
        if delay > 0:
            time.sleep(delay)  # throttled: see login budget
        supplied = (form.get("token") or "").encode("utf-8", "replace")
        if not hmac.compare_digest(supplied, server.token_bytes):
            server.record_auth_failure(self._client_ip())
            body = _layout(
                "Log in",
                _page_login(self._csrf_for(session_id)),
                error="Invalid access token.",
                authed=False,
            )
            self._send(401, body)
            return
        server.reset_auth_failures(self._client_ip())
        new_session = secrets.token_urlsafe(32)  # rotate on privilege gain
        server.discard_session(session_id)
        server.add_session(new_session)
        self._redirect("/", {"Set-Cookie": self._cookie_header(new_session)})

    # -- pages and actions --------------------------------------------------
    def _render_page(self, path: str, query: dict, csrf: str) -> tuple:
        """Return (title, body_html) for a GET page."""
        service, store = self.server.service, self.server.store
        if path == "/":
            return "Dashboard", _page_dashboard(service, store, csrf)
        if path == "/bookings":
            return "Bookings", _page_bookings(service, store, csrf, query)
        if path == "/customers":
            return "Customers", _page_customers(service, store, csrf)
        if path == "/services":
            return "Services", _page_services(service, store, csrf)
        if path == "/resources":
            return "Resources", _page_resources(service, store, csrf)
        if path == "/waitlist":
            return "Waitlist", _page_waitlist(service, store, csrf)
        if path == "/reports":
            return "Reports", _page_reports(service, store, csrf, query)
        if path == "/logout":
            return "Log out", _page_logout(csrf)
        raise NotFoundError("Page not found")

    def _dispatch_get(self, path: str, query: dict, csrf: str) -> None:
        msg = _query_value(query, "msg")
        try:
            title, body = self._render_page(path, query, csrf)
        except BookDeskError as exc:
            status = 404 if isinstance(exc, NotFoundError) else 400
            self._error_page(status, str(exc))
            return
        self._send(200, _layout(title, body, csrf=csrf, msg=msg))

    def _dispatch_post(self, path: str, form: dict,
                       session_id: Optional[str]) -> None:
        server: _Server = self.server  # type: ignore[assignment]
        if path == "/logout":
            server.discard_session(session_id)
            self._redirect(
                "/login",
                {"Set-Cookie": self._cookie_header("", clear=True)},
            )
            return
        action = _POST_ROUTES.get(path)
        if action is None:
            self._error_page(404, "Page not found.")
            return
        try:
            location = action(server.service, server.store, form)
        except NotFoundError as exc:
            self._error_page(404, str(exc))
            return
        except (ConflictError, StateError) as exc:
            self._error_page(409, str(exc))
            return
        except BookDeskError as exc:
            self._error_page(400, str(exc))
            return
        self._redirect(location)


def _validate_token(token: Any) -> bytes:
    if not isinstance(token, str) or len(token) < MIN_TOKEN_LENGTH:
        raise AuthError(
            f"a token of at least {MIN_TOKEN_LENGTH} characters is required"
        )
    if len(token) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in token):
        raise AuthError("token contains invalid characters")
    return token.encode("utf-8")


def _validate_server_options(secure_cookies, max_handler_threads,
                             handler_wait_seconds, login_max_failures,
                             login_delay_base_seconds,
                             login_delay_max_seconds) -> None:
    if not isinstance(secure_cookies, bool):
        raise ValidationError("secure_cookies must be a boolean")
    if (
        isinstance(max_handler_threads, bool)
        or not isinstance(max_handler_threads, int)
        or not 1 <= max_handler_threads <= 256
    ):
        raise ValidationError(
            "max_handler_threads must be an integer between 1 and 256"
        )
    if (
        isinstance(login_max_failures, bool)
        or not isinstance(login_max_failures, int)
        or not 1 <= login_max_failures <= 100
    ):
        raise ValidationError(
            "login_max_failures must be an integer between 1 and 100"
        )
    for name, value, maximum in (
        ("handler_wait_seconds", handler_wait_seconds, 10),
        ("login_delay_base_seconds", login_delay_base_seconds, 60),
        ("login_delay_max_seconds", login_delay_max_seconds, 60),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not 0 <= value <= maximum
        ):
            raise ValidationError(
                f"{name} must be a number between 0 and {maximum}"
            )
    if login_delay_base_seconds > login_delay_max_seconds:
        raise ValidationError(
            "login_delay_base_seconds must not exceed "
            "login_delay_max_seconds"
        )


def make_server(service: Any, host: str = "127.0.0.1", port: int = 8000,
                token: Optional[str] = None,
                allowed_hosts: Optional[Any] = None, *,
                secure_cookies: bool = False,
                max_handler_threads: int = MAX_HANDLER_THREADS,
                handler_wait_seconds: float = 0.5,
                login_max_failures: int = LOGIN_MAX_FAILURES,
                login_delay_base_seconds: float = LOGIN_DELAY_BASE_SECONDS,
                login_delay_max_seconds: float = LOGIN_DELAY_MAX_SECONDS,
                ) -> ThreadingHTTPServer:
    """Create (but do not start) the BookDesk Pro web server.

    ``token`` is mandatory and must be at least 16 characters, otherwise
    :class:`AuthError` is raised and no server is created.  Pass
    ``port=0`` for an ephemeral port (see ``server.server_address``).
    ``allowed_hosts`` overrides the default Host allowlist (bind host
    plus localhost variants); entries may include a port.

    ``secure_cookies`` adds the ``Secure`` attribute to the session
    cookie (for TLS reverse-proxy deployments; off by default so
    plain-HTTP local use keeps working).  ``max_handler_threads``
    caps concurrent handler threads (excess connections wait up to
    ``handler_wait_seconds``, then get 503).  The ``login_*``
    parameters tune per-IP failed-login throttling: after
    ``login_max_failures`` failures each further attempt is delayed
    exponentially from ``login_delay_base_seconds``, capped at
    ``login_delay_max_seconds``; a success resets the budget.
    """
    token_bytes = _validate_token(token)
    _validate_server_options(
        secure_cookies, max_handler_threads, handler_wait_seconds,
        login_max_failures, login_delay_base_seconds,
        login_delay_max_seconds,
    )
    if not isinstance(host, str) or not host.strip() or any(
        c in host for c in " \t/@\\"
    ):
        raise ValidationError("host must be a non-empty host name or address")
    host = host.strip()
    if isinstance(port, bool) or not isinstance(port, int) or not (
        0 <= port <= 65535
    ):
        raise ValidationError("port must be an integer between 0 and 65535")
    resolved_service, store = _resolve_service(service)
    if allowed_hosts is None:
        hosts = {"localhost", "127.0.0.1", "::1"}
        bind_host = _normalize_host(host)
        if bind_host and bind_host not in ("0.0.0.0", "::"):
            hosts.add(bind_host)
    else:
        hosts = set()
        for entry in allowed_hosts:
            normalized = _normalize_host(entry)
            if normalized is None:
                raise ValidationError(f"invalid allowed host: {entry!r}")
            hosts.add(normalized)
        if not hosts:
            raise ValidationError("allowed_hosts must not be empty")
    server_class = _Server6 if ":" in host else _Server
    return server_class(
        (host, port), _Handler, resolved_service, store, token_bytes,
        frozenset(hosts),
        secure_cookies=secure_cookies,
        max_handler_threads=max_handler_threads,
        handler_wait_seconds=handler_wait_seconds,
        login_max_failures=login_max_failures,
        login_delay_base_seconds=login_delay_base_seconds,
        login_delay_max_seconds=login_delay_max_seconds,
    )


def serve(service: Any, host: str = "127.0.0.1", port: int = 8000,
          token: Optional[str] = None,
          allowed_hosts: Optional[Any] = None, *,
          secure_cookies: bool = False,
          max_handler_threads: int = MAX_HANDLER_THREADS,
          handler_wait_seconds: float = 0.5,
          login_max_failures: int = LOGIN_MAX_FAILURES,
          login_delay_base_seconds: float = LOGIN_DELAY_BASE_SECONDS,
          login_delay_max_seconds: float = LOGIN_DELAY_MAX_SECONDS,
          ) -> None:
    """Run the web UI until interrupted (Ctrl-C).  See make_server."""
    server = make_server(
        service, host, port, token,
        allowed_hosts=allowed_hosts,
        secure_cookies=secure_cookies,
        max_handler_threads=max_handler_threads,
        handler_wait_seconds=handler_wait_seconds,
        login_max_failures=login_max_failures,
        login_delay_base_seconds=login_delay_base_seconds,
        login_delay_max_seconds=login_delay_max_seconds,
    )
    bound_host, bound_port = server.server_address[0], server.server_address[1]
    print(f"BookDesk Pro web UI on http://{bound_host}:{bound_port}/ "
          f"(token required)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
