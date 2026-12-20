"""Local web dashboard for BakeryDesk Pro (standard library only).

Binds to 127.0.0.1 by default and always requires an access token:
open ``http://127.0.0.1:8769/?token=<token>`` once and a session
cookie is set. All rendered values are HTML-escaped. Read-only pages:
dashboard, production sheet, products/food cost, inventory/expiry,
cake orders, arrears, staff hours. No external assets are loaded.

Every response carries ``Cache-Control: no-store``, a restrictive
``Content-Security-Policy`` (only the page's own inline style is
allowed) and ``X-Frame-Options: DENY``. Tokens are always at least
16 characters from a URL/cookie-safe charset, and an empty host is
rejected instead of binding all interfaces. Keep the dashboard on
localhost: it shows customer data and plain HTTP has no transport
encryption.
"""

from __future__ import annotations

import html
import ipaddress
import re
import secrets
import sys
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import reports
from .domain import format_milli
from .errors import BakeryError, ValidationError
from .services import BakeryService

MIN_TOKEN_LENGTH = 16
DEFAULT_PORT = 8769

_NAV = (
    ("Dashboard", "/"),
    ("Production", "/production"),
    ("Products", "/products"),
    ("Inventory", "/inventory"),
    ("Cake orders", "/cakes"),
    ("Arrears", "/arrears"),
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
    if key.endswith("_percent_x100") and isinstance(value, int):
        sign = "-" if value < 0 else ""
        return _esc(f"{sign}{abs(value) // 100}.{abs(value) % 100:02d}%")
    if key.endswith("_milli") and isinstance(value, int):
        return _esc(format_milli(value))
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
<title>{_esc(title)} - BakeryDesk Pro</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #2b2118; }}
nav {{ margin-bottom: 1.5rem; }}
table {{ border-collapse: collapse; margin: 1rem 0; }}
th, td {{ border: 1px solid #d8c9b8; padding: 0.35rem 0.6rem;
  text-align: left; font-size: 0.92rem; }}
th {{ background: #f7efe4; }}
.cards {{ display: flex; flex-wrap: wrap; gap: 1rem; }}
.card {{ border: 1px solid #d8c9b8; border-radius: 8px; padding: 1rem;
  min-width: 10rem; background: #fdf9f3; }}
.card .value {{ font-size: 1.5rem; font-weight: 600; }}
</style></head>
<body>
<h1>BakeryDesk Pro</h1>
<nav>{nav}</nav>
<h2>{_esc(title)}</h2>
{body}
</body></html>"""
    return document.encode("utf-8")


def render_page(service: BakeryService, path: str) -> tuple[int, bytes]:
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
                ("Sales today", fmt_cents(data["sales_today_gross_cents"])),
                ("Finished stock (units)", data["finished_stock_qty"]),
                ("Production planned", data["production_planned"]),
                ("In production", data["production_in_production"]),
                ("Low-stock ingredients", data["low_stock_ingredients"]),
                ("Expiring within 7 days",
                 data["expiring_ingredients_7d"]),
                ("Upcoming cake orders", data["upcoming_cake_orders"]),
                ("Arrears", fmt_cents(data["arrears_total_cents"])),
            ))
        best = reports.best_sellers(service, limit=10)
        body = (f'<div class="cards">{cards}</div><h3>Best sellers</h3>'
                + _table(best, (("product_name", "Product"),
                                ("qty_sold", "Qty sold"),
                                ("gross_cents", "Gross"))))
        return 200, _page("Dashboard", body)
    if path == "/production":
        sheet = reports.daily_production_sheet(service)
        body = _table(sheet["production_orders"], (
            ("start_at", "Starts"), ("end_at", "Ends"),
            ("product_name", "Product"), ("batches", "Batches"),
            ("qty_planned", "Qty planned"),
            ("station_name", "Station"), ("status", "Status")))
        body += "<h3>Ingredient requirements (planned)</h3>" + _table(
            sheet["ingredient_requirements"], (
                ("ingredient_name", "Ingredient"),
                ("required", "Required"), ("stock", "Stock"),
                ("shortfall", "Shortfall"), ("unit", "Unit")))
        return 200, _page(f"Production sheet {sheet['date']}", body)
    if path == "/products":
        rows = reports.food_cost_report(service)
        return 200, _page("Products and food cost", _table(rows, (
            ("product_name", "Product"), ("category", "Category"),
            ("unit_cost_cents", "Unit cost"),
            ("sale_price_cents", "Shelf price"),
            ("food_cost_percent_x100", "Food cost"),
            ("margin_cents", "Margin"))))
    if path == "/inventory":
        rows = service.list_ingredients()
        body = _table(rows, (
            ("name", "Ingredient"), ("unit", "Unit"),
            ("stock", "Stock"), ("available", "Available"),
            ("low_stock", "Low-stock level"),
            ("expiry_date", "Expiry"), ("supplier", "Supplier"),
            ("stock_value_cents", "Stock value")))
        expiry = reports.expiry_report(service)
        body += "<h3>Finished batches expiring soon</h3>" + _table(
            expiry["finished_batches"], (
                ("product_name", "Product"),
                ("qty_remaining", "Qty left"),
                ("expires_at", "Expires")))
        return 200, _page("Inventory", body)
    if path == "/cakes":
        rows = reports.upcoming_cake_orders(service, days=30)
        return 200, _page("Upcoming cake orders", _table(rows, (
            ("pickup_at", "Pickup"), ("title", "Cake"),
            ("customer_name", "Customer"), ("flavor", "Flavor"),
            ("size", "Size"), ("inscription", "Inscription"),
            ("status", "Status"), ("gross_cents", "Gross"),
            ("balance_cents", "Balance"))))
    if path == "/arrears":
        aging = reports.arrears_aging(service)
        summary = (f"<p>Total arrears: "
                   f"{_esc(fmt_cents(aging['total_cents']))} "
                   f"across {_esc(aging['count'])} documents</p>")
        return 200, _page("Arrears", summary + _table(aging["rows"], (
            ("kind", "Document"), ("id", "ID"),
            ("customer_name", "Customer"), ("due_on", "Due"),
            ("days_overdue", "Days overdue"), ("bucket", "Bucket"),
            ("balance_cents", "Balance"))))
    if path == "/staff":
        rows = reports.staff_hours(service)
        return 200, _page("Staff hours", _table(rows, (
            ("staff_name", "Staff"), ("shifts", "Shifts"),
            ("minutes", "Minutes"), ("cost_cents", "Labor cost"))))
    return 404, _page("Not found", "<p>Unknown page.</p>")


class _Handler(BaseHTTPRequestHandler):
    server_version = "BakeryDeskPro/1.0"

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass

    def _authenticated(self, query) -> bool:
        token = self.server.access_token  # type: ignore[attr-defined]
        supplied = (query.get("token") or [None])[0]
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
        morsel = jar.get("bakerydesk_token")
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
                f"bakerydesk_token={token}; HttpOnly; SameSite=Strict; "
                "Path=/"))
        try:
            status, body = render_page(
                self.server.service, parsed.path)  # type: ignore[attr-defined]
        except BakeryError as exc:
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
    # "" is NOT loopback: binding it listens on all interfaces.
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~-]+$")


def make_server(service: BakeryService, host="127.0.0.1",
                port=DEFAULT_PORT, token=None) -> ThreadingHTTPServer:
    """Build (but do not start) the dashboard server."""
    if not isinstance(host, str) or not host.strip():
        raise ValidationError(
            "Host must not be empty (an empty host binds all "
            "interfaces); use 127.0.0.1 for local-only access.")
    host = host.strip()
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 0 <= port <= 65535:
        raise ValidationError(
            f"Port must be an integer between 0 and 65535, got {port!r}.")
    if token is None:
        token = secrets.token_urlsafe(24)
    if not isinstance(token, str) or not _TOKEN_RE.match(token):
        raise ValidationError(
            "Token may only contain letters, digits and . _ ~ - "
            "(it travels in a URL and a cookie).")
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValidationError(
            f"Dashboard token must be at least {MIN_TOKEN_LENGTH} "
            "characters.")
    if not _is_loopback(host):
        print(f"Warning: dashboard bound to {host} over plain HTTP; "
              "customer data will cross the network unencrypted.",
              file=sys.stderr)
    server = ThreadingHTTPServer((host, port), _Handler)
    server.service = service  # type: ignore[attr-defined]
    server.access_token = token  # type: ignore[attr-defined]
    return server


def serve(service: BakeryService, host="127.0.0.1", port=DEFAULT_PORT,
          token=None) -> int:
    server = make_server(service, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    print(f"BakeryDesk Pro dashboard: "
          f"http://{host}:{actual_port}/?token={server.access_token}")  # type: ignore[attr-defined]
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0
