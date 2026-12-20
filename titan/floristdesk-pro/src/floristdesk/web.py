"""Local web dashboard for FloristDesk Pro (standard library only).

Binds to 127.0.0.1 and always requires an access token: open
``http://127.0.0.1:8771/?token=<token>`` once and a session cookie is
set. All rendered values are HTML-escaped. Read views: dashboard,
production sheet, inventory/expiry, arrangements, orders, deliveries,
arrears, subscriptions, occasions. Basic forms: add a customer, add a
flower variety, record waste, advance an order status. No external
assets are loaded.

Every response carries ``Cache-Control: no-store``, a restrictive
Content-Security-Policy and ``X-Frame-Options: DENY``. Keep the
dashboard on localhost: it shows customer data and plain HTTP has no
transport encryption.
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
from .errors import FloristError, ValidationError
from .services import FloristService

MIN_TOKEN_LENGTH = 16
DEFAULT_PORT = 8771
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{16,}$")

_NAV = (
    ("Dashboard", "/"),
    ("Production", "/production"),
    ("Inventory", "/inventory"),
    ("Arrangements", "/arrangements"),
    ("Orders", "/orders"),
    ("Deliveries", "/deliveries"),
    ("Arrears", "/arrears"),
    ("Subscriptions", "/subscriptions"),
    ("Occasions", "/occasions"),
    ("Customers", "/customers"),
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
    if isinstance(value, bool):
        return "yes" if value else "no"
    return _esc(value)


def _table(rows, columns) -> str:
    if not rows:
        return "<p>No records.</p>"
    head = "".join(f"<th>{_esc(label)}</th>" for _key, label in columns)
    body = []
    for row in rows:
        cells = "".join(f"<td>{_fmt_cell(key, row.get(key))}</td>"
                        for key, _label in columns)
        body.append(f"<tr>{cells}</tr>")
    return (f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table>")


def _page(title: str, body: str) -> bytes:
    nav = " | ".join(f'<a href="{_esc(path)}">{_esc(label)}</a>'
                     for label, path in _NAV)
    document = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - FloristDesk Pro</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #26301f; }}
nav {{ margin-bottom: 1.5rem; line-height: 1.9; }}
table {{ border-collapse: collapse; margin: 1rem 0; }}
th, td {{ border: 1px solid #cfd8c3; padding: 0.35rem 0.6rem;
  text-align: left; font-size: 0.92rem; }}
th {{ background: #eef4e4; }}
.cards {{ display: flex; flex-wrap: wrap; gap: 1rem; }}
.card {{ border: 1px solid #cfd8c3; border-radius: 8px; padding: 1rem;
  min-width: 10rem; background: #f8fbf2; }}
.card .value {{ font-size: 1.5rem; font-weight: 600; }}
form {{ margin: 1rem 0; padding: 1rem; border: 1px solid #cfd8c3;
  border-radius: 8px; max-width: 34rem; }}
label {{ display: block; margin: 0.5rem 0; }}
input, select {{ margin-left: 0.5rem; }}
</style></head>
<body>
<h1>FloristDesk Pro</h1>
<nav>{nav}</nav>
<h2>{_esc(title)}</h2>
{body}
</body></html>"""
    return document.encode("utf-8")


def render_page(service: FloristService, path: str) -> tuple[int, bytes]:
    """Render one dashboard page. Returns (status, body bytes).

    Kept separate from the HTTP handler so tests can exercise every
    page without sockets.
    """
    if path == "/":
        data = reports.dashboard(service)
        today = data["today"]
        cards = "".join(
            f'<div class="card"><div>{_esc(label)}</div>'
            f'<div class="value">{_esc(value)}</div></div>'
            for label, value in (
                ("Date", data["date"]),
                ("Gross today", fmt_cents(today["gross_cents"])),
                ("Orders scheduled", today["orders_scheduled"]),
                ("Low-stock varieties", len(data["low_stock"])),
                ("Expiring soon (batches)", len(data["expiring_soon"])),
                ("Arrears", fmt_cents(data["arrears_total_cents"])),
                ("Subscriptions due", len(data["subscriptions_due"])),
            ))
        body = f'<div class="cards">{cards}</div>'
        body += "<h3>Low stock</h3>" + _table(data["low_stock"], (
            ("name", "Variety"), ("color", "Color"),
            ("usable_stems", "Usable stems"),
            ("low_stock_stems", "Low-stock level")))
        body += "<h3>Upcoming occasions</h3>" + _table(
            data["occasions_upcoming"], (
                ("customer_name", "Customer"), ("kind", "Kind"),
                ("recipient_name", "Recipient"), ("next_on", "Next"),
                ("days_until", "Days until")))
        return 200, _page("Dashboard", body)
    if path == "/production":
        data = reports.production_sheet(service)
        body = _table(data["orders"], (
            ("id", "Order"), ("customer_name", "Customer"),
            ("status", "Status"), ("fulfillment", "Fulfillment"),
            ("scheduled_at", "Scheduled"),
            ("recipient_name", "Recipient"), ("gross_cents", "Gross")))
        body += "<h3>Stem needs (not yet consumed)</h3>" + _table(
            data["stem_needs"], (
                ("variety_name", "Variety"), ("color", "Color"),
                ("needed_stems", "Needed"), ("usable_stems", "Usable"),
                ("shortfall_stems", "Shortfall")))
        return 200, _page("Production sheet", body)
    if path == "/inventory":
        alerts = service.stock_alerts()
        body = "<h3>Varieties</h3>" + _table(service.list_varieties(), (
            ("id", "ID"), ("name", "Variety"), ("color", "Color"),
            ("stock_stems", "Stems"), ("usable_stems", "Usable"),
            ("low_stock_stems", "Low level"),
            ("stem_cost_cents", "Stem cost")))
        body += "<h3>Batches (FEFO order)</h3>" + _table(
            service.list_batches(), (
                ("id", "Batch"), ("variety_name", "Variety"),
                ("variety_color", "Color"), ("qty_remaining", "Stems"),
                ("received_on", "Received"), ("expires_on", "Expires"),
                ("days_left", "Days left"), ("expired", "Expired")))
        body += "<h3>Low stock</h3>" + _table(alerts["low_stock"], (
            ("name", "Variety"), ("usable_stems", "Usable"),
            ("low_stock_stems", "Low level")))
        body += """
<h3>Add a flower variety</h3>
<form method="post" action="/varieties/add">
<label>Name <input name="name" required></label>
<label>Color <input name="color"></label>
<label>Stem cost (cents) <input name="stem_cost_cents" type="number"
  min="0" value="0"></label>
<label>Shelf life (days) <input name="default_shelf_life_days"
  type="number" min="0" value="7"></label>
<label>Low-stock level (stems) <input name="low_stock_stems"
  type="number" min="0" value="0"></label>
<button type="submit">Add variety</button>
</form>
<h3>Record waste</h3>
<form method="post" action="/waste/add">
<label>Variety ID <input name="variety_id" type="number" min="1"
  required></label>
<label>Stems <input name="stems" type="number" min="1" required></label>
<label>Reason <select name="reason">
<option>expired</option><option>wilted</option><option>damaged</option>
<option>unsold</option><option>production_loss</option>
<option>other</option></select></label>
<button type="submit">Record waste</button>
</form>"""
        return 200, _page("Inventory", body)
    if path == "/arrangements":
        body = _table(service.list_arrangements(), (
            ("id", "ID"), ("name", "Arrangement"), ("category", "Category"),
            ("price_cents", "Price"), ("cost_cents", "Cost"),
            ("margin_cents", "Margin"),
            ("margin_percent_x100", "Margin %")))
        return 200, _page("Arrangements", body)
    if path == "/orders":
        body = _table(service.list_orders(), (
            ("id", "Order"), ("customer_name", "Customer"),
            ("kind", "Kind"), ("status", "Status"),
            ("fulfillment", "Fulfillment"), ("scheduled_at", "Scheduled"),
            ("recipient_name", "Recipient"), ("card_message", "Card"),
            ("gross_cents", "Gross"), ("paid_cents", "Paid"),
            ("balance_cents", "Balance")))
        body += """
<h3>Advance an order</h3>
<form method="post" action="/orders/transition">
<label>Order ID <input name="order_id" type="number" min="1"
  required></label>
<label>New status <select name="status">
<option>confirmed</option><option>in_production</option>
<option>ready</option><option>out_for_delivery</option>
<option>delivered</option><option>picked_up</option>
<option>cancelled</option></select></label>
<button type="submit">Apply</button>
</form>"""
        return 200, _page("Orders", body)
    if path == "/deliveries":
        data = reports.delivery_load_report(service)
        body = _table(data["slots"], (
            ("id", "Slot"), ("slot_date", "Date"),
            ("start_time", "From"), ("end_time", "To"),
            ("capacity", "Capacity"), ("booked", "Booked"),
            ("remaining", "Remaining")))
        body += "<h3>By driver</h3>" + _table(data["by_driver"], (
            ("driver_name", "Driver"), ("deliveries", "Deliveries"),
            ("gross_cents", "Gross")))
        return 200, _page("Deliveries", body)
    if path == "/arrears":
        data = reports.arrears_aging_report(service)
        body = f"<p>Total open balance: " \
               f"<strong>{_esc(fmt_cents(data['total_balance_cents']))}" \
               f"</strong></p>"
        body += _table(data["invoices"], (
            ("kind", "Kind"), ("entity_id", "ID"),
            ("customer_name", "Customer"),
            ("due_on", "Due"), ("balance_cents", "Balance"),
            ("days_overdue", "Days overdue"), ("bucket", "Bucket")))
        return 200, _page("Arrears", body)
    if path == "/subscriptions":
        body = _table(service.list_subscriptions(), (
            ("id", "ID"), ("customer_name", "Customer"),
            ("arrangement_name", "Arrangement"), ("frequency", "Frequency"),
            ("status", "Status"), ("next_due_on", "Next due"),
            ("fulfillment", "Fulfillment")))
        return 200, _page("Subscriptions", body)
    if path == "/occasions":
        body = _table(service.upcoming_occasions(within_days=30), (
            ("customer_name", "Customer"), ("kind", "Kind"),
            ("recipient_name", "Recipient"), ("next_on", "Next"),
            ("days_until", "Days until"), ("remind_on", "Remind on"),
            ("reminder_due", "Reminder due")))
        return 200, _page("Occasions", body)
    if path == "/customers":
        body = _table(service.list_customers(), (
            ("id", "ID"), ("name", "Customer"), ("kind", "Kind"),
            ("phone", "Phone"), ("email", "Email"),
            ("credit_limit_cents", "Credit limit"),
            ("outstanding_cents", "Outstanding")))
        body += """
<h3>Add a customer</h3>
<form method="post" action="/customers/add">
<label>Name <input name="name" required></label>
<label>Kind <select name="kind"><option>retail</option>
<option>corporate</option></select></label>
<label>Phone <input name="phone"></label>
<label>Email <input name="email"></label>
<label>Credit limit (cents, corporate) <input
  name="credit_limit_cents" type="number" min="0" value="0"></label>
<button type="submit">Add customer</button>
</form>"""
        return 200, _page("Customers", body)
    return 404, _page("Not found", "<p>That page does not exist.</p>")


def handle_post(service: FloristService, path: str,
                form: dict) -> tuple[int, str]:
    """Apply one dashboard form. Returns (status, redirect-or-message)."""
    def field(name, default=""):
        values = form.get(name) or [default]
        return values[0]

    def int_field(name, default=0):
        raw = field(name, str(default)).strip()
        try:
            return int(raw) if raw else default
        except ValueError:
            raise ValidationError(f"{name} must be an integer.") from None

    if path == "/customers/add":
        service.add_customer(
            field("name"), kind=field("kind", "retail"),
            phone=field("phone"), email=field("email"),
            credit_limit_cents=int_field("credit_limit_cents"))
        return 303, "/customers"
    if path == "/varieties/add":
        service.add_variety(
            field("name"), color=field("color"),
            stem_cost_cents=int_field("stem_cost_cents"),
            default_shelf_life_days=int_field("default_shelf_life_days", 7),
            low_stock_stems=int_field("low_stock_stems"))
        return 303, "/inventory"
    if path == "/waste/add":
        service.record_waste(int_field("variety_id"), int_field("stems"),
                             reason=field("reason", "unsold"))
        return 303, "/inventory"
    if path == "/orders/transition":
        service.transition_order(int_field("order_id"), field("status"))
        return 303, "/orders"
    return 404, "Not found."


def validate_token(token) -> str:
    if not isinstance(token, str) or not _TOKEN_RE.match(token):
        raise ValidationError(
            "Access token must be at least 16 characters from "
            "A-Z, a-z, 0-9, '-' and '_'.")
    return token


def validate_host(host: str) -> str:
    """Loopback only: the dashboard shows customer data over plain
    HTTP, so binding a LAN/all-interfaces address is refused."""
    if not host or not host.strip():
        raise ValidationError(
            "Host must not be empty (that would bind all interfaces); "
            "use 127.0.0.1.")
    host = host.strip()
    if host == "localhost":
        return host
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValidationError(
            f"Host must be a loopback address (127.0.0.1, ::1 or "
            f"'localhost'), got {host!r}.") from None
    if not address.is_loopback:
        raise ValidationError(
            f"Refusing to bind {host}: the dashboard is localhost-only "
            "(127.0.0.1, ::1 or 'localhost') because it shows "
            "customer data over plain HTTP.")
    return host


def validate_port(port) -> int:
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 0 <= port <= 65535:
        raise ValidationError(
            f"Port must be an integer between 0 and 65535, got {port!r}.")
    return port


def make_server(service: FloristService, *, host="127.0.0.1",
                port=DEFAULT_PORT, token=None) -> ThreadingHTTPServer:
    host = validate_host(host)
    port = validate_port(port)
    token = validate_token(token) if token else secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        server_version = "FloristDeskPro/1.0"

        def log_message(self, *_args):  # keep the console quiet
            pass

        def _authorized(self, query) -> bool:
            # Compare as bytes: compare_digest on str raises
            # TypeError for non-ASCII input, which must be a clean
            # 401, never a crashed handler.
            supplied = (query.get("token") or [""])[0]
            if supplied and secrets.compare_digest(
                    supplied.encode("utf-8", "replace"),
                    token.encode("utf-8")):
                return True
            try:
                jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            except cookies.CookieError:
                return False
            morsel = jar.get("floristdesk_token")
            return bool(morsel and secrets.compare_digest(
                morsel.value.encode("utf-8", "replace"),
                token.encode("utf-8")))

        def _send(self, status, body: bytes, *, set_cookie=False,
                  redirect=None):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; "
                "form-action 'self'; base-uri 'none'")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            if set_cookie:
                self.send_header(
                    "Set-Cookie",
                    f"floristdesk_token={token}; Path=/; HttpOnly; "
                    "SameSite=Strict")
            if redirect:
                self.send_header("Location", redirect)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if not self._authorized(query):
                self._send(401, _page(
                    "Access token required",
                    "<p>Open the dashboard URL printed in the console, "
                    "including its token.</p>"))
                return
            try:
                status, body = render_page(service, parsed.path)
            except FloristError as exc:
                status, body = 400, _page("Error", f"<p>{_esc(exc)}</p>")
            self._send(status, body,
                       set_cookie=bool(query.get("token")))

        def do_POST(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if not self._authorized(query):
                self._send(401, _page("Access token required",
                                      "<p>Token required.</p>"))
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length < 0 or length > 1_000_000:
                self._send(413, _page("Error", "<p>Form too large.</p>"))
                return
            raw = self.rfile.read(length).decode("utf-8", "replace")
            form = parse_qs(raw)
            try:
                status, target = handle_post(service, parsed.path, form)
            except FloristError as exc:
                self._send(400, _page("Error", f"<p>{_esc(exc)}</p>"))
                return
            if status == 303:
                self._send(303, b"", redirect=target)
            else:
                self._send(status, _page("Error", f"<p>{_esc(target)}</p>"))

    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        raise FloristError(
            f"Cannot start the dashboard on {host}:{port}: "
            f"{exc.strerror or exc}. Is another copy already running, "
            "or is the port in use?") from None
    server.floristdesk_token = token  # for the CLI banner / tests
    return server


def serve(service: FloristService, *, host="127.0.0.1",
          port=DEFAULT_PORT, token=None) -> None:
    server = make_server(service, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    print(f"FloristDesk Pro dashboard: http://{host}:{actual_port}/"
          f"?token={server.floristdesk_token}", file=sys.stderr)
    print("Keep this window open. Press Ctrl+C to stop.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
