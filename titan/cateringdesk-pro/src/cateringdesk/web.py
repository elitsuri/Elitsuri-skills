"""Local web dashboard for CateringDesk Pro (standard library only).

Binds to 127.0.0.1 by default and always requires an access token:
open ``http://127.0.0.1:8768/?token=<token>`` once and a session
cookie is set. All rendered values are HTML-escaped. Read-only pages:
dashboard, upcoming events, clients, quotes, arrears, equipment,
staff hours. No external assets are loaded.

Every response carries ``Cache-Control: no-store``, a restrictive
``Content-Security-Policy`` (only the page's own inline style is
allowed) and ``X-Frame-Options: DENY``. Binding a non-loopback host
requires a token of at least 16 characters. Keep the dashboard on
localhost: it shows client data and plain HTTP has no transport
encryption.
"""

from __future__ import annotations

import html
import ipaddress
import secrets
import sys
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import reports
from .errors import CateringError, ValidationError
from .services import CateringService

MIN_TOKEN_LENGTH = 16
DEFAULT_PORT = 8768

_NAV = (
    ("Dashboard", "/"),
    ("Upcoming events", "/events"),
    ("Clients", "/clients"),
    ("Quotes", "/quotes"),
    ("Arrears", "/arrears"),
    ("Equipment", "/equipment"),
    ("Staff hours", "/staff"),
)


def fmt_cents(cents) -> str:
    """Format integer cents as e.g. ``1,234.56 NIS``."""
    if cents is None:
        return "-"
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole:,}.{fraction:02d} NIS"


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fmt_cell(key, value) -> str:
    if value is None:
        return "-"
    if key.endswith("_cents") and isinstance(value, int):
        return _esc(fmt_cents(value))
    return _esc(value)


def _table(rows, columns) -> str:
    if not rows:
        return "<p>No records.</p>"
    head = "".join(f"<th>{_esc(label)}</th>" for _key, label in columns)
    body = []
    for row in rows:
        cells = "".join(
            f"<td>{_fmt_cell(key, row.get(key))}</td>"
            for key, _label in columns)
        body.append(f"<tr>{cells}</tr>")
    return (f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table>")


def _page(title: str, body: str) -> bytes:
    nav = " | ".join(
        f'<a href="{_esc(path)}">{_esc(label)}</a>' for label, path in _NAV)
    document = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - CateringDesk Pro</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #1c2733; }}
nav {{ margin-bottom: 1.5rem; }}
table {{ border-collapse: collapse; margin: 1rem 0; }}
th, td {{ border: 1px solid #c9d4de; padding: 0.35rem 0.6rem;
  text-align: left; font-size: 0.92rem; }}
th {{ background: #eef3f7; }}
.cards {{ display: flex; flex-wrap: wrap; gap: 1rem; }}
.card {{ border: 1px solid #c9d4de; border-radius: 8px; padding: 1rem;
  min-width: 10rem; background: #f8fbfd; }}
.card .value {{ font-size: 1.5rem; font-weight: 600; }}
</style></head>
<body>
<h1>CateringDesk Pro</h1>
<nav>{nav}</nav>
<h2>{_esc(title)}</h2>
{body}
</body></html>"""
    return document.encode("utf-8")


def render_page(service: CateringService, path: str) -> tuple[int, bytes]:
    """Render one dashboard page. Returns (status, body bytes).

    Kept separate from the HTTP handler so tests can exercise every
    page (including HTML escaping) without a socket.
    """
    if path == "/":
        data = reports.dashboard(service)
        cards = "".join(
            f'<div class="card"><div>{_esc(label)}</div>'
            f'<div class="value">{_esc(value)}</div></div>'
            for label, value in (
                ("Upcoming confirmed (30d)", data["upcoming_confirmed_30d"]),
                ("Open quotes", data["open_quotes"]),
                ("Open quotes gross", fmt_cents(data["open_quotes_gross_cents"])),
                ("Cash collected", fmt_cents(data["cash_collected_cents"])),
                ("Unpaid balance", fmt_cents(data["unpaid_balance_cents"])),
                ("Events with balance", data["events_with_balance"]),
            ))
        statuses = [{"status": k, "events": v}
                    for k, v in sorted(data["events_by_status"].items())]
        body = (f'<div class="cards">{cards}</div>'
                + _table(statuses, (("status", "Event status"),
                                    ("events", "Events"))))
        return 200, _page("Dashboard", body)
    if path == "/events":
        rows = reports.upcoming_events(service, days=90)
        return 200, _page("Upcoming events", _table(rows, (
            ("start_at", "Starts"), ("title", "Title"),
            ("client_name", "Client"), ("venue_name", "Venue"),
            ("event_type", "Type"), ("status", "Status"),
            ("expected_guests", "Expected"),
            ("guaranteed_guests", "Guaranteed"),
            ("balance_cents", "Balance"), ("prep_pending", "Prep pending"))))
    if path == "/clients":
        rows = service.list_clients()
        return 200, _page("Clients", _table(rows, (
            ("name", "Name"), ("phone", "Phone"), ("email", "Email"),
            ("dietary_notes", "Dietary"), ("allergy_notes", "Allergies"),
            ("active", "Active"))))
    if path == "/quotes":
        rows = service.list_quotes()
        return 200, _page("Quotes", _table(rows, (
            ("id", "ID"), ("event_id", "Event"), ("status", "Status"),
            ("billable_guests", "Guests"),
            ("per_guest_cents", "Per guest"), ("net_cents", "Net"),
            ("vat_cents", "VAT"), ("gross_cents", "Gross"),
            ("deposit_required_cents", "Deposit required"),
            ("valid_until", "Valid until"))))
    if path == "/arrears":
        aging = reports.arrears_aging(service)
        rows = reports.unpaid_balances(service)
        summary = (
            f"<p>Total arrears: {_esc(fmt_cents(aging['total_arrears_cents']))}"
            f" | Not yet due: {_esc(fmt_cents(aging['not_yet_due_cents']))}</p>")
        return 200, _page("Arrears", summary + _table(rows, (
            ("event_id", "Event"), ("client_name", "Client"),
            ("start_at", "Event date"), ("status", "Status"),
            ("amount_due_cents", "Due"), ("paid_cents", "Paid"),
            ("balance_cents", "Balance"),
            ("days_since_event", "Days since event"))))
    if path == "/equipment":
        rows = reports.equipment_utilization(service)
        return 200, _page("Equipment", _table(rows, (
            ("name", "Item"), ("quantity_total", "Owned"),
            ("reservations", "Reservations"), ("lost_units", "Lost"),
            ("damage_charges_cents", "Damage charges"),
            ("utilization_percent", "Utilization %"))))
    if path == "/staff":
        rows = reports.staff_hours(service)
        return 200, _page("Staff hours", _table(rows, (
            ("staff_name", "Staff"), ("shifts", "Shifts"),
            ("hours", "Hours"), ("cost_cents", "Labor cost"))))
    return 404, _page("Not found", "<p>Unknown page.</p>")


class _Handler(BaseHTTPRequestHandler):
    server_version = "CateringDeskPro/1.0"

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass

    def _authenticated(self, query) -> bool:
        token = self.server.access_token  # type: ignore[attr-defined]
        supplied = (query.get("token") or [None])[0]
        # Compare as UTF-8 bytes: compare_digest on str raises
        # TypeError for non-ASCII input, which must be a plain 401,
        # never a crashed handler.
        if supplied and secrets.compare_digest(
                supplied.encode("utf-8", "surrogatepass"),
                token.encode("utf-8")):
            return True
        header = self.headers.get("Cookie", "")
        jar = cookies.SimpleCookie()
        try:
            jar.load(header)
        except cookies.CookieError:
            return False
        morsel = jar.get("cateringdesk_token")
        return bool(morsel and secrets.compare_digest(
            morsel.value.encode("utf-8", "surrogatepass"),
            token.encode("utf-8")))

    def _send(self, status, body, extra_headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if not self._authenticated(query):
            self._send(401, _page(
                "Access token required",
                "<p>Open the dashboard URL printed by the serve "
                "command, including its token.</p>"))
            return
        headers = []
        if query.get("token"):
            token = self.server.access_token  # type: ignore[attr-defined]
            headers.append((
                "Set-Cookie",
                f"cateringdesk_token={token}; HttpOnly; SameSite=Strict; "
                "Path=/"))
        try:
            status, body = render_page(
                self.server.service, parsed.path)  # type: ignore[attr-defined]
        except CateringError as exc:
            status, body = 400, _page("Error", f"<p>{_esc(exc)}</p>")
        self._send(status, body, headers)

    do_HEAD = do_GET

    def _method_not_allowed(self):
        self._send(405, _page("Method not allowed",
                              "<p>The dashboard is read-only.</p>"))

    do_POST = _method_not_allowed
    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed


def _is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def make_server(service: CateringService, host="127.0.0.1",
                port=DEFAULT_PORT, token=None) -> ThreadingHTTPServer:
    """Build (but do not start) the dashboard server."""
    if token is None:
        token = secrets.token_urlsafe(24)
    if len(token) < MIN_TOKEN_LENGTH:
        if not _is_loopback(host):
            raise ValidationError(
                f"Binding {host} requires a token of at least "
                f"{MIN_TOKEN_LENGTH} characters.")
        print("Warning: short dashboard token; prefer the generated one.",
              file=sys.stderr)
    if not _is_loopback(host):
        print(f"Warning: dashboard bound to {host} over plain HTTP; "
              "client data will cross the network unencrypted.",
              file=sys.stderr)
    server = ThreadingHTTPServer((host, port), _Handler)
    server.service = service  # type: ignore[attr-defined]
    server.access_token = token  # type: ignore[attr-defined]
    return server


def serve(service: CateringService, host="127.0.0.1", port=DEFAULT_PORT,
          token=None) -> int:
    server = make_server(service, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    print(f"CateringDesk Pro dashboard: "
          f"http://{host}:{actual_port}/?token={server.access_token}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0
