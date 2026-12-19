"""Local web interface for HotelDesk Pro (standard library only).

Security model (see docs/SPEC.md):
- Binding a non-localhost host without a token is refused.
- When a token is configured, requests must present it as a Bearer
  header, the ``hoteldesk_token`` cookie, or a one-time ``?token=``
  query parameter (which sets an HttpOnly cookie).  Comparisons are
  constant-time over UTF-8 bytes, so non-ASCII tokens work.
- Every POST must carry a CSRF field, including in no-token
  (localhost-only) mode, where the secret is a per-server random
  value rendered into the forms.  The only exemption is a POST
  authenticated with an ``Authorization: Bearer`` header (no ambient
  authority a cross-origin form could ride on); cookie, query-token
  and tokenless POSTs all require the field.  A mismatched
  ``Origin``/``Referer`` header on a non-Bearer POST is also refused.
- The Host header is checked against an allowlist (``localhost``,
  loopback IP literals, plus the configured host) to blunt
  DNS-rebinding attacks.  Names that merely start with ``127.`` are
  not loopback and are refused.
- Every response carries security headers; all dynamic text is
  HTML-escaped; request bodies are capped at 1 MiB; rendered tables
  are capped at 500 rows; connections time out; errors never leak
  stack traces.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import secrets
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

try:  # pragma: no cover - exercised once sibling modules land
    from .errors import HotelDeskError, ValidationError
except ImportError:  # pragma: no cover - standalone fallback
    class HotelDeskError(Exception):
        """Fallback base error when errors.py is unavailable."""

    class ValidationError(HotelDeskError):
        """Fallback validation error when errors.py is unavailable."""

try:  # pragma: no cover
    from .domain import format_cents as _domain_format_cents
except ImportError:  # pragma: no cover
    _domain_format_cents = None

MAX_BODY_BYTES = 1024 * 1024
MAX_RENDERED_ROWS = 500
REQUEST_TIMEOUT_SECONDS = 30
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
ROOM_STATUSES = ("clean", "dirty", "cleaning", "out_of_order")
HOUSEKEEPING_STATUSES = ("pending", "in_progress", "done")
MAINTENANCE_STATUSES = ("open", "in_progress", "resolved")
MAINTENANCE_PRIORITIES = ("low", "normal", "high", "urgent")
CHARGE_KINDS = (
    "room", "breakfast", "minibar", "laundry", "parking", "other",
    "cancellation_fee", "tax",
)
PAYMENT_METHODS = ("cash", "card", "transfer", "other")
CHANNELS = ("direct", "phone", "walk_in", "ota", "other")

_SECURITY_HEADERS = (
    ("Content-Security-Policy",
     "default-src 'self'; style-src 'unsafe-inline'; "
     "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
)

_STYLE = (
    "body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:64rem;"
    "padding:0 1rem;color:#1c2430;background:#f7f8fa}"
    "nav a{margin-right:1rem}table{border-collapse:collapse;background:#fff;"
    "margin:1rem 0}th,td{border:1px solid #ccd;padding:.35rem .6rem;"
    "text-align:left}form{background:#fff;border:1px solid #ccd;"
    "padding:1rem;margin:1rem 0}label{display:block;margin:.4rem 0}"
    "input,select,textarea{padding:.3rem}.stats{display:flex;gap:1rem;"
    "flex-wrap:wrap}.stat{background:#fff;border:1px solid #ccd;"
    "padding:1rem;min-width:9rem}.stat b{display:block;font-size:1.4rem}"
    ".error{background:#fdecea;border:1px solid #c0392b;padding:1rem}"
)


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _money(cents) -> str:
    if isinstance(cents, bool) or not isinstance(cents, int):
        return _esc(cents)
    if _domain_format_cents is not None:
        return _esc(_domain_format_cents(cents))
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def _is_local_host(host: str) -> bool:
    """True only for ``localhost`` or a loopback IP literal.

    ``127.evil.example`` is a DNS name, not a loopback address, and
    must not pass: the 127.0.0.0/8 range is accepted only when the
    whole host parses as an IPv4/IPv6 address with ``is_loopback``.
    """
    host = (host or "").strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _digest_eq(candidate: str, expected: str) -> bool:
    """Constant-time comparison that tolerates non-ASCII values.

    ``hmac.compare_digest`` rejects non-ASCII ``str`` inputs, so both
    sides are compared as bytes.  Header values arrive decoded as
    latin-1 by ``http.server``; a client that sent UTF-8 bytes in a
    header is recovered by re-encoding as latin-1, while query/form
    values arrive as proper text and match via UTF-8.
    """
    expected_bytes = (expected or "").encode("utf-8")
    candidate = candidate or ""
    if hmac.compare_digest(candidate.encode("utf-8"), expected_bytes):
        return True
    try:
        latin1_bytes = candidate.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(latin1_bytes, expected_bytes)


def _csrf_value(secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"), b"hoteldesk-csrf", hashlib.sha256
    ).hexdigest()


def _table(rows, empty="No records.") -> str:
    rows = list(rows or [])
    if not rows:
        return f"<p>{_esc(empty)}</p>"
    total = len(rows)
    truncated = total > MAX_RENDERED_ROWS
    if truncated:
        rows = rows[:MAX_RENDERED_ROWS]
    keys: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            for key in row:
                if key not in keys:
                    keys.append(key)
    if not keys:
        return f"<p>{_esc(empty)}</p>"
    head = "".join(f"<th>{_esc(k)}</th>" for k in keys)
    body = []
    for row in rows:
        cells = []
        for key in keys:
            value = row.get(key, "") if isinstance(row, dict) else ""
            if key.endswith("_cents"):
                cells.append(f"<td>{_money(value)}</td>")
            else:
                cells.append(f"<td>{_esc(value)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    note = (
        f"<p>Showing first {MAX_RENDERED_ROWS} of {total} records.</p>"
        if truncated else ""
    )
    return f"<table><tr>{head}</tr>{''.join(body)}</table>{note}"


def _options(values, selected=None) -> str:
    out = []
    for value in values:
        if isinstance(value, tuple):
            val, label = value
        else:
            val = label = value
        mark = " selected" if str(val) == str(selected) else ""
        out.append(f'<option value="{_esc(val)}"{mark}>{_esc(label)}</option>')
    return "".join(out)


class _App:
    """Holds service + auth state shared by request handlers."""

    def __init__(self, service, host, token):
        self.service = service
        self.host = (host or "").strip().lower().strip("[]")
        self.token = token or None
        # CSRF secret: derived from the token when configured (per SPEC),
        # otherwise a per-server random secret for form rendering.
        self.csrf_secret = self.token or secrets.token_hex(32)

    # -- page scaffolding -------------------------------------------------
    def page(self, title, body, csrf):
        nav = "".join(
            f'<a href="{href}">{label}</a>'
            for href, label in (
                ("/", "Dashboard"), ("/rooms", "Rooms"),
                ("/reservations", "Reservations"), ("/guests", "Guests"),
                ("/housekeeping", "Housekeeping"), ("/reports", "Reports"),
            )
        )
        return (
            "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{_esc(title)} - HotelDesk Pro</title>"
            f"<style>{_STYLE}</style></head><body>"
            f"<header><h1>HotelDesk Pro</h1><nav>{nav}</nav></header>"
            f"<main><h2>{_esc(title)}</h2>{body}</main></body></html>"
        )

    def csrf_field(self):
        return (
            '<input type="hidden" name="csrf" '
            f'value="{_esc(_csrf_value(self.csrf_secret))}">'
        )

    def form(self, action, inner, button):
        return (
            f'<form method="post" action="{_esc(action)}">'
            f"{self.csrf_field()}{inner}"
            f'<button type="submit">{_esc(button)}</button></form>'
        )

    # -- GET pages ---------------------------------------------------------
    def dashboard_page(self):
        from . import reports

        data = reports.dashboard(self.service)
        stats = []
        for key in (
            "date", "total_rooms", "occupied_tonight", "arrivals",
            "departures", "dirty_rooms", "open_maintenance",
            "pending_housekeeping",
        ):
            if key in data:
                stats.append(
                    f'<div class="stat"><span>{_esc(key)}</span>'
                    f"<b>{_esc(data[key])}</b></div>"
                )
        for key in ("revenue_mtd_cents", "arrears_cents"):
            if key in data:
                stats.append(
                    f'<div class="stat"><span>{_esc(key)}</span>'
                    f"<b>{_money(data[key])}</b></div>"
                )
        body = f'<div class="stats">{"".join(stats)}</div>'
        body += "<h3>Arrivals today</h3>" + _table(
            data.get("arrivals_list"), "No arrivals today.")
        body += "<h3>Departures today</h3>" + _table(
            data.get("departures_list"), "No departures today.")
        return self.page("Dashboard", body, None)

    def rooms_page(self):
        svc = self.service
        rooms = svc.list_rooms()
        room_types = svc.list_room_types()
        body = "<h3>Rooms</h3>" + _table(rooms, "No rooms yet.")
        body += "<h3>Room types</h3>" + _table(room_types, "No room types yet.")
        type_options = _options(
            [(t["id"], t.get("name", t["id"])) for t in room_types])
        room_options = _options(
            [(r["id"], r.get("number", r["id"])) for r in rooms])
        body += "<h3>Add room</h3>" + self.form(
            "/rooms/add",
            f'<label>Room type <select name="room_type_id">{type_options}'
            "</select></label>"
            '<label>Number <input name="number" required></label>'
            '<label>Floor <input name="floor" type="number" value="0"></label>'
            f'<label>Status <select name="status">{_options(ROOM_STATUSES)}'
            "</select></label>"
            '<label>Notes <input name="notes"></label>',
            "Add room",
        )
        body += "<h3>Set room status</h3>" + self.form(
            "/rooms/status",
            f'<label>Room <select name="room_id">{room_options}</select></label>'
            f'<label>Status <select name="status">{_options(ROOM_STATUSES)}'
            "</select></label>",
            "Update status",
        )
        body += self._maintenance_section(room_options)
        return self.page("Rooms", body, None)

    def _maintenance_section(self, room_options=None):
        svc = self.service
        if room_options is None:
            room_options = _options(
                [(r["id"], r.get("number", r["id"]))
                 for r in svc.list_rooms()])
        tickets = svc.list_maintenance()
        ticket_options = _options(
            [(t["id"], t.get("title", t["id"])) for t in tickets])
        body = "<h3>Maintenance</h3>" + _table(tickets, "No maintenance tickets.")
        body += self.form(
            "/maintenance/add",
            f'<label>Room <select name="room_id">{room_options}</select></label>'
            '<label>Title <input name="title" required></label>'
            f'<label>Priority <select name="priority">'
            f"{_options(MAINTENANCE_PRIORITIES, 'normal')}</select></label>"
            '<label>Notes <input name="notes"></label>',
            "Add ticket",
        )
        body += self.form(
            "/maintenance/status",
            f'<label>Ticket <select name="id">{ticket_options}</select></label>'
            f'<label>Status <select name="status">'
            f"{_options(MAINTENANCE_STATUSES)}</select></label>",
            "Update ticket",
        )
        return body

    def reservations_page(self):
        svc = self.service
        reservations = svc.list_reservations()
        guests = svc.list_guests()
        rooms = svc.list_rooms()
        res_options = _options([(r["id"], f"#{r['id']}") for r in reservations])
        body = "<h3>Reservations</h3>" + _table(
            reservations, "No reservations yet.")
        today = date.today().isoformat()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        body += "<h3>New reservation</h3>" + self.form(
            "/reservations/create",
            '<label>Guest <select name="guest_id">'
            + _options([(g["id"], g.get("full_name", g["id"])) for g in guests])
            + '</select></label><label>Room <select name="room_id">'
            + _options([(r["id"], r.get("number", r["id"])) for r in rooms])
            + "</select></label>"
            f'<label>Check-in <input name="check_in" type="date" '
            f'value="{today}" required></label>'
            f'<label>Check-out <input name="check_out" type="date" '
            f'value="{tomorrow}" required></label>'
            '<label>Adults <input name="adults" type="number" value="1" '
            'min="1"></label>'
            '<label>Children <input name="children" type="number" value="0" '
            'min="0"></label>'
            f'<label>Channel <select name="channel">{_options(CHANNELS)}'
            "</select></label>"
            '<label>Deposit <input name="deposit" value="0"></label>'
            '<label>Notes <input name="notes"></label>',
            "Create reservation",
        )
        for action, label, date_name in (
            ("/reservations/check-in", "Check in", "date"),
            ("/reservations/check-out", "Check out", "date"),
            ("/reservations/cancel", "Cancel reservation", "cancel_date"),
        ):
            body += f"<h3>{label}</h3>" + self.form(
                action,
                f'<label>Reservation <select name="id">{res_options}'
                "</select></label>"
                f'<label>Date <input name="{date_name}" type="date" '
                f'value="{today}"></label>',
                label,
            )
        body += "<h3>Add charge</h3>" + self.form(
            "/charges/add",
            f'<label>Reservation <select name="reservation_id">{res_options}'
            "</select></label>"
            f'<label>Kind <select name="kind">{_options(CHARGE_KINDS)}'
            "</select></label>"
            '<label>Amount <input name="amount" required></label>'
            '<label>Description <input name="description"></label>',
            "Add charge",
        )
        body += "<h3>Add payment</h3>" + self.form(
            "/payments/add",
            f'<label>Reservation <select name="reservation_id">{res_options}'
            "</select></label>"
            '<label>Amount <input name="amount" required></label>'
            f'<label>Method <select name="method">{_options(PAYMENT_METHODS)}'
            "</select></label>"
            '<label>Reference <input name="reference"></label>',
            "Add payment",
        )
        return self.page("Reservations", body, None)

    def guests_page(self):
        guests = self.service.list_guests()
        body = "<h3>Guests</h3>" + _table(guests, "No guests yet.")
        body += "<h3>Add guest</h3>" + self.form(
            "/guests/add",
            '<label>Full name <input name="full_name" required></label>'
            '<label>Email <input name="email" type="email"></label>'
            '<label>Phone <input name="phone"></label>'
            '<label>Country <input name="country"></label>'
            '<label>Notes <input name="notes"></label>',
            "Add guest",
        )
        return self.page("Guests", body, None)

    def housekeeping_page(self):
        svc = self.service
        tasks = svc.list_housekeeping()
        body = "<h3>Housekeeping tasks</h3>" + _table(tasks, "No tasks.")
        body += "<h3>Set task status</h3>" + self.form(
            "/housekeeping/status",
            '<label>Task <select name="id">'
            + _options([(t["id"], f"#{t['id']}") for t in tasks])
            + "</select></label>"
            f'<label>Status <select name="status">'
            f"{_options(HOUSEKEEPING_STATUSES)}</select></label>",
            "Update task",
        )
        body += self._maintenance_section()
        return self.page("Housekeeping", body, None)

    def reports_page(self, query):
        from . import reports

        start = _first(query, "start") or date.today().isoformat()
        end = _first(query, "end") or (
            date.today() + timedelta(days=7)).isoformat()
        body = (
            '<form method="get" action="/reports">'
            f'<label>Start <input name="start" type="date" '
            f'value="{_esc(start)}"></label>'
            f'<label>End <input name="end" type="date" '
            f'value="{_esc(end)}"></label>'
            '<button type="submit">Run report</button></form>'
        )
        occ = reports.occupancy_report(self.service, start, end)
        rows = occ.get("rows") or next(
            (v for v in occ.values()
             if isinstance(v, list) and v and isinstance(v[0], dict)), [])
        body += "<h3>Occupancy</h3>" + _table(rows, "No occupancy rows.")
        totals = {k: v for k, v in occ.items()
                  if not isinstance(v, (list, dict))}
        if totals:
            body += _table([totals])
        body += "<h3>Revenue by room type</h3>" + _table(
            reports.revenue_by_room_type(self.service, start, end))
        body += "<h3>Channel mix</h3>" + _table(
            reports.channel_mix(self.service, start, end))
        body += "<h3>Arrears</h3>" + _table(
            reports.arrears(self.service), "No arrears.")
        return self.page("Reports", body, None)

    # -- POST actions -------------------------------------------------------
    def handle_post(self, path, form):
        """Run one form action; return the redirect target path."""
        svc = self.service

        def val(*names, default=""):
            for name in names:
                if form.get(name):
                    return form[name]
            return default

        def int_val(*names, default=None):
            raw = val(*names, default="")
            if raw == "":
                if default is not None:
                    return default
                raise ValidationError(f"{names[0]} is required")
            try:
                return int(raw)
            except (TypeError, ValueError):
                raise ValidationError(f"{names[0]} must be an integer")

        if path in ("/rooms/status",):
            svc.set_room_status(int_val("room_id", "id"), val("status"))
            return "/rooms"
        if path in ("/rooms/add", "/rooms"):
            svc.add_room(
                int_val("room_type_id"), val("number"),
                floor=int_val("floor", default=0),
                status=val("status", default="clean") or "clean",
                notes=val("notes"),
            )
            return "/rooms"
        if path in ("/reservations/create", "/reservations"):
            svc.create_reservation(
                int_val("guest_id"), int_val("room_id"),
                val("check_in"), val("check_out"),
                adults=int_val("adults", default=1),
                children=int_val("children", default=0),
                channel=val("channel", default="direct") or "direct",
                deposit=val("deposit", default="0") or "0",
                notes=val("notes"),
            )
            return "/reservations"
        if path == "/reservations/cancel":
            svc.cancel_reservation(
                int_val("id", "reservation_id"),
                cancel_date=val("cancel_date", "date") or None)
            return "/reservations"
        if path == "/reservations/check-in":
            svc.check_in(int_val("id", "reservation_id"),
                         on_date=val("date", "on_date") or None)
            return "/reservations"
        if path == "/reservations/check-out":
            svc.check_out(int_val("id", "reservation_id"),
                          on_date=val("date", "on_date") or None)
            return "/reservations"
        if path in ("/charges/add", "/charges"):
            svc.add_charge(
                int_val("reservation_id", "id"), val("kind"),
                val("amount"), description=val("description"),
                charge_date=val("charge_date", "date") or None)
            return "/reservations"
        if path in ("/payments/add", "/payments"):
            svc.add_payment(
                int_val("reservation_id", "id"), val("amount"),
                method=val("method", default="card") or "card",
                paid_date=val("paid_date", "date") or None,
                reference=val("reference"))
            return "/reservations"
        if path == "/housekeeping/status":
            svc.set_housekeeping_status(int_val("id"), val("status"))
            return "/housekeeping"
        if path in ("/maintenance/add", "/maintenance"):
            svc.add_maintenance(
                int_val("room_id"), val("title"),
                priority=val("priority", default="normal") or "normal",
                reported_date=val("reported_date", "date") or None,
                notes=val("notes"))
            return "/housekeeping"
        if path == "/maintenance/status":
            svc.set_maintenance_status(
                int_val("id"), val("status"),
                on_date=val("date", "on_date") or None)
            return "/housekeeping"
        if path in ("/guests/add", "/guests"):
            svc.add_guest(
                val("full_name", "name"), email=val("email"),
                phone=val("phone"), country=val("country"),
                notes=val("notes"))
            return "/guests"
        raise _NotFound(path)


class _NotFound(Exception):
    pass


def _first(query, name):
    values = query.get(name) or []
    return values[0] if values else ""


def make_server(service, host, port, token=None):
    """Create (but do not start) the HotelDesk HTTP server.

    Raises ValidationError when binding a non-localhost host without a
    token.  ``port`` may be 0 for an ephemeral port (tests).
    """
    host = (host or "").strip()
    if not _is_local_host(host) and not token:
        raise ValidationError(
            "refusing to bind a non-localhost host without a token; "
            "set HOTELDESK_TOKEN")
    app = _App(service, host, token)

    class Handler(BaseHTTPRequestHandler):
        server_version = "HotelDeskPro/1.0"
        protocol_version = "HTTP/1.1"
        # Drop idle/slow connections instead of holding threads open.
        timeout = REQUEST_TIMEOUT_SECONDS

        # -- plumbing ------------------------------------------------------
        def log_message(self, *args):  # keep test/CLI output clean
            pass

        def _send(self, status, body, content_type="text/html; charset=utf-8",
                  extra=(), head_only=False):
            payload = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            for name, value in _SECURITY_HEADERS:
                self.send_header(name, value)
            for name, value in extra:
                self.send_header(name, value)
            self.end_headers()
            if not head_only and payload:
                self.wfile.write(payload)

        def _error(self, status, message, head_only=False):
            body = app.page(
                "Error",
                f'<div class="error">{_esc(message)}</div>', None)
            self._send(status, body, head_only=head_only)

        def _host_allowed(self):
            raw = self.headers.get("Host", "")
            if not raw:
                return False
            host = raw.strip().lower()
            if host.startswith("["):  # [::1]:port
                host = host[1:].split("]", 1)[0]
            else:
                host = host.split(":", 1)[0]
            return _is_local_host(host) or (app.host and host == app.host)

        def _authenticate(self, query):
            """Return (ok, method, set_cookie)."""
            if not app.token:
                return True, "none", False
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                candidate = auth[7:].strip()
                if _digest_eq(candidate, app.token):
                    return True, "bearer", False
            cookie = self.headers.get("Cookie", "")
            for part in cookie.split(";"):
                name, _, value = part.strip().partition("=")
                if name == "hoteldesk_token" and _digest_eq(
                        unquote(value), app.token):
                    return True, "cookie", False
            candidate = _first(query, "token")
            if candidate and _digest_eq(candidate, app.token):
                return True, "query", True
            return False, "none", False

        def _cookie_header(self):
            # Percent-encode so non-ASCII / special-character tokens
            # survive the Set-Cookie header round-trip.
            return (
                "Set-Cookie",
                f"hoteldesk_token={quote(app.token, safe='')}; Path=/; "
                "HttpOnly; SameSite=Strict",
            )

        def _origin_allowed(self):
            """Reject non-Bearer POSTs with a cross-origin Origin/Referer."""
            host_header = self.headers.get("Host", "").strip().lower()
            for header in ("Origin", "Referer"):
                value = self.headers.get(header, "").strip()
                if not value:
                    continue
                netloc = urlparse(value).netloc.lower()
                if netloc and netloc != host_header:
                    return False
            return True

        def _dispatch(self, method):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            head_only = method == "HEAD"
            try:
                if not self._host_allowed():
                    return self._error(400, "Host not allowed.", head_only)
                ok, auth_method, set_cookie = self._authenticate(query)
                if not ok:
                    return self._send(
                        401,
                        app.page("Unauthorized",
                                 '<div class="error">Authentication '
                                 "required.</div>", None),
                        extra=(("WWW-Authenticate", "Bearer"),),
                        head_only=head_only)
                extra = (self._cookie_header(),) if set_cookie else ()
                if method in ("GET", "HEAD"):
                    pages = {
                        "/": lambda: app.dashboard_page(),
                        "/rooms": lambda: app.rooms_page(),
                        "/reservations": lambda: app.reservations_page(),
                        "/guests": lambda: app.guests_page(),
                        "/housekeeping": lambda: app.housekeeping_page(),
                        "/reports": lambda: app.reports_page(query),
                    }
                    render = pages.get(path)
                    if render is None:
                        return self._error(404, "Page not found.", head_only)
                    return self._send(200, render(), extra=extra,
                                      head_only=head_only)
                if method == "POST":
                    return self._handle_post(path, auth_method, extra)
                return self._error(405, "Method not allowed.", head_only)
            except _NotFound:
                return self._error(404, "Page not found.", head_only)
            except HotelDeskError as exc:
                return self._error(400, str(exc) or "Invalid request.",
                                   head_only)
            except BrokenPipeError:
                raise
            except Exception:  # never leak stack traces to the client
                return self._error(500, "Internal server error.", head_only)

        def _handle_post(self, path, auth_method, extra):
            length_raw = self.headers.get("Content-Length")
            try:
                length = int(length_raw) if length_raw else 0
            except ValueError:
                return self._error(400, "Invalid Content-Length.")
            if length < 0:
                return self._error(400, "Invalid Content-Length.")
            if length > MAX_BODY_BYTES:
                return self._error(413, "Request body too large.")
            raw = self.rfile.read(length) if length else b""
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                return self._error(400, "Request body must be UTF-8.")
            form = {k: v[0] for k, v in parse_qs(text).items()}
            # CSRF: required on every POST except Bearer-authenticated
            # API calls (an Authorization header is not ambient
            # authority a cross-origin form can ride on).  This covers
            # cookie auth, ?token= auth, and tokenless localhost mode
            # alike; in tokenless mode the secret is the per-server
            # random value rendered into the forms, so a cross-origin
            # page that cannot read our pages cannot forge a POST.
            if auth_method != "bearer":
                if not self._origin_allowed():
                    return self._error(403, "Cross-origin POST refused.")
                expected = _csrf_value(app.csrf_secret)
                if not _digest_eq(form.get("csrf", ""), expected):
                    return self._error(403, "Invalid CSRF token.")
            target = app.handle_post(path, form)
            self._send(303, "", extra=extra + (("Location", target),))

        def do_GET(self):
            self._dispatch("GET")

        def do_HEAD(self):
            self._dispatch("HEAD")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_DELETE(self):
            self._dispatch("DELETE")

    bind_host = host if host else "127.0.0.1"
    server = ThreadingHTTPServer((bind_host, int(port)), Handler)
    server.daemon_threads = True
    return server


def serve(service, host, port, token=None):
    """Serve forever (until KeyboardInterrupt)."""
    server = make_server(service, host, port, token=token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
