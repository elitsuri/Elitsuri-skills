"""Localhost web dashboard for BarberDesk Pro (stdlib http.server).

Binds 127.0.0.1 only — the shop's data never leaves the computer.
Binding loopback alone does not stop DNS rebinding, so every
request must also carry a localhost Host header (127.0.0.1 or
localhost, optional port) and POSTs with an Origin/Referer must
come from a localhost origin. All mutations are POST-only and
require the per-process CSRF token embedded in forms. Every
interpolated value is HTML-escaped. Malformed requests get a 400,
never a dropped connection.
"""
from __future__ import annotations

import html
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .domain import money_str
from .errors import BarberError
from .reports import Reports

_CSRF_TOKEN = secrets.token_urlsafe(32)


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _page(title, body):
    nav = "".join(
        f'<a href="{href}">{label}</a> '
        for href, label in (("/", "Dashboard"), ("/clients", "Clients"),
                            ("/barbers", "Barbers"), ("/chairs", "Chairs"),
                            ("/appointments", "Appointments"),
                            ("/walkins", "Walk-ins"),
                            ("/inventory", "Inventory"),
                            ("/reports", "Reports")))
    return (f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{_esc(title)} - BarberDesk Pro</title>"
            f"<style>body{{font-family:system-ui,sans-serif;margin:2rem;"
            f"max-width:1100px}}table{{border-collapse:collapse}}"
            f"td,th{{border:1px solid #ccc;padding:.35rem .6rem;"
            f"text-align:left}}nav a{{margin-right:.8rem}}"
            f".warn{{color:#b00;font-weight:600}}</style></head><body>"
            f"<h1>BarberDesk Pro</h1><nav>{nav}</nav>{body}</body></html>")


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def _csrf_field():
    return f'<input type="hidden" name="csrf" value="{_esc(_CSRF_TOKEN)}">'


def render_dashboard(service, csrf_token=None):
    summary = Reports(service).summary()
    currency = service.get_settings()["currency"]
    overdue = summary["sanitation_overdue_chairs"]
    warn = (f'<p class="warn">Sanitation overdue: '
            f'{_esc(", ".join(overdue))}</p>') if overdue else ""
    body = (
        f"<h2>Dashboard - {_esc(summary['date'])}</h2>{warn}"
        f"<p>Clients: {summary['clients']} | Barbers: {summary['barbers']} "
        f"| Chairs: {summary['chairs']} | Appointments today: "
        f"{summary['appointments_today']} | Walk-ins waiting: "
        f"{summary['walkins_waiting']} | Low-stock items: "
        f"{summary['low_stock']}</p>"
        f"<p>Collected today: "
        f"{_esc(money_str(summary['revenue_today']['collected_cents'], currency))}"
        f" (tips {_esc(money_str(summary['revenue_today']['tips_cents'], currency))})</p>"
        f"<h3>Add walk-in</h3>"
        f'<form method="post" action="/walkins">{_csrf_field()}'
        f'<label>Name <input name="client_name" required></label> '
        f'<label>Service ID <input name="service_id" type="number" '
        f'min="1" required></label> '
        f'<button type="submit">Add to queue</button></form>')
    return _page("Dashboard", body)


def render_clients(service, csrf_token=None):
    rows = []
    for client in service.list_clients():
        flag = " NO-SHOW FLAG" if service.client_flagged_no_show(client) else ""
        rows.append([_esc(client["id"]), _esc(client["name"]),
                     _esc(client["email"]), _esc(client["phone"]),
                     _esc(client["style_notes"]),
                     _esc(client["allergies"]),
                     _esc(client["no_show_count"]) + _esc(flag),
                     _esc(client["consent_expires_on"] or "-")])
    body = ("<h2>Clients</h2>" + _table(
        ["ID", "Name", "Email", "Phone", "Style notes", "Allergies",
         "No-shows", "Consent expires"], rows)
        + f'<h3>Add client</h3><form method="post" action="/clients">'
          f'{_csrf_field()}'
          f'<label>Name <input name="name" required></label> '
          f'<label>Email <input name="email" type="email"></label> '
          f'<label>Phone <input name="phone"></label> '
          f'<button type="submit">Add</button></form>')
    return _page("Clients", body)


def render_barbers(service):
    rows = [[_esc(b["id"]), _esc(b["name"]), _esc(b["specialties"]),
             _esc(b["license_expires_on"] or "MISSING"),
             _esc(f"{b['commission_bps'] / 100:.1f}%")]
            for b in service.list_barbers()]
    return _page("Barbers", "<h2>Barbers</h2>" + _table(
        ["ID", "Name", "Specialties", "License expires", "Commission"],
        rows))


def render_chairs(service, csrf_token=None):
    rows = []
    for chair in service.list_chairs():
        sanitation = chair["sanitation"]
        state = "fresh" if sanitation["fresh"] else "OVERDUE"
        rows.append([
            _esc(chair["id"]), _esc(chair["name"]),
            _esc(chair["chair_type"]),
            "out of service" if chair["out_of_service"] else "in service",
            _esc(state), _esc(sanitation["last_at"] or "never"),
            f'<form method="post" action="/chairs/sanitation">'
            f'{_csrf_field()}<input type="hidden" name="chair_id" '
            f'value="{chair["id"]}">'
            f'<button type="submit">Log sanitation</button></form>'])
    return _page("Chairs", "<h2>Chairs</h2>" + _table(
        ["ID", "Name", "Type", "State", "Sanitation", "Last disinfection",
         ""], rows))


def render_appointments(service, csrf_token=None):
    clients = {c["id"]: c["name"] for c in service.list_clients()}
    barbers = {b["id"]: b["name"] for b in service.list_barbers()}
    services = {s["id"]: s["name"] for s in service.list_services()}
    rows = [[_esc(a["id"]), _esc(a["starts_at"]),
             _esc(clients.get(a["client_id"], "?")),
             _esc(barbers.get(a["barber_id"], "?")),
             _esc(services.get(a["service_id"], "?")),
             _esc(a["status"]),
             _esc(money_str(a["deposit_paid_cents"]))]
            for a in service.list_appointments()]
    body = ("<h2>Appointments</h2>" + _table(
        ["ID", "Starts", "Client", "Barber", "Service", "Status",
         "Deposit paid"], rows)
        + f'<h3>Book appointment</h3>'
          f'<form method="post" action="/appointments">{_csrf_field()}'
          f'<label>Client ID <input name="client_id" type="number" min="1" required></label> '
          f'<label>Barber ID <input name="barber_id" type="number" min="1" required></label> '
          f'<label>Service ID <input name="service_id" type="number" min="1" required></label> '
          f'<label>Chair ID <input name="chair_id" type="number" min="1"></label> '
          f'<label>Starts <input name="starts_at" placeholder="2026-02-03T10:00" required></label> '
          f'<button type="submit">Book</button></form>')
    return _page("Appointments", body)


def render_walkins(service, csrf_token=None):
    rows = [[_esc(w["id"]), _esc(w["client_name"]),
             _esc(w["arrived_at"]),
             _esc(w["estimated_wait_minutes"])]
            for w in service.walkin_queue()]
    return _page("Walk-ins", "<h2>Walk-in queue</h2>" + _table(
        ["ID", "Name", "Arrived", "Est. wait (min)"], rows))


def render_inventory(service):
    rows = [[_esc(p["sku"]), _esc(p["name"]), _esc(p["category"]),
             _esc(money_str(p["price_cents"])), _esc(p["stock_qty"]),
             _esc(p["reorder_point"]),
             "LOW" if p["stock_qty"] <= p["reorder_point"] else ""]
            for p in service.list_products()]
    return _page("Inventory", "<h2>Inventory</h2>" + _table(
        ["SKU", "Name", "Category", "Price", "Stock", "Reorder point", ""],
        rows))


def render_reports(service):
    reports = Reports(service)
    today = service.today()
    month_start = today.replace(day=1)
    summary = reports.revenue_summary(month_start, today)
    no_show = reports.no_show_rate(month_start, today)
    currency = service.get_settings()["currency"]
    rate = ("n/a (no finished appointments)" if no_show["rate"] is None
            else f"{no_show['rate'] * 100:.1f}% of {no_show['denominator']}")
    body = (
        f"<h2>Reports (month to date)</h2>"
        f"<p>Collected: {_esc(money_str(summary['collected_cents'], currency))} "
        f"| Invoiced: {_esc(money_str(summary['invoiced_cents'], currency))} "
        f"| VAT: {_esc(money_str(summary['vat_cents'], currency))} "
        f"| Open balance: {_esc(money_str(summary['open_balance_cents'], currency))}</p>"
        f"<p>No-show rate: {_esc(rate)}</p>")
    return _page("Reports", body)


_ROUTES = {
    "/": render_dashboard,
    "/clients": render_clients,
    "/barbers": render_barbers,
    "/chairs": render_chairs,
    "/appointments": render_appointments,
    "/walkins": render_walkins,
    "/inventory": render_inventory,
    "/reports": render_reports,
}


def _int_form(form, field, required=True):
    raw = (form.get(field) or [""])[0].strip()
    if not raw:
        if required:
            raise BarberError(f"{field} is required")
        return None
    try:
        return int(raw)
    except ValueError:
        raise BarberError(f"{field} must be a number") from None


_LOCAL_HOSTS = ("127.0.0.1", "localhost")


def _host_is_local(host_header):
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):  # IPv6 literal: not an allowed host here
        return False
    host = host.split(":", 1)[0]
    return host in _LOCAL_HOSTS


def _origin_is_local(value):
    if not value:
        return True  # absent Origin/Referer: CSRF token still applies
    parsed = urlparse(value)
    return (parsed.hostname or "").lower() in _LOCAL_HOSTS


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console quiet
            pass

        def _send(self, status, body):
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'unsafe-inline'; "
                "frame-ancestors 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def _check_host(self):
            if not _host_is_local(self.headers.get("Host")):
                self._send(403, _page(
                    "Forbidden",
                    "<p>Invalid Host header.</p>"))
                return False
            return True

        def do_GET(self):
            if not self._check_host():
                return
            path = urlparse(self.path).path
            renderer = _ROUTES.get(path)
            if renderer is None:
                self._send(404, _page("Not found", "<p>Not found.</p>"))
                return
            try:
                self._send(200, renderer(service))
            except BarberError as exc:
                self._send(400, _page("Error", f"<p>{_esc(exc)}</p>"))
            except Exception:
                self._send(500, _page("Error",
                                      "<p>Internal error.</p>"))

        def do_POST(self):
            if not self._check_host():
                return
            if not _origin_is_local(self.headers.get("Origin")) or \
                    not _origin_is_local(self.headers.get("Referer")):
                self._send(403, _page("Forbidden",
                                      "<p>Invalid Origin.</p>"))
                return
            path = urlparse(self.path).path
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                self._send(400, _page(
                    "Error", "<p>Invalid Content-Length.</p>"))
                return
            if length < 0:
                self._send(400, _page(
                    "Error", "<p>Invalid Content-Length.</p>"))
                return
            if length > 1_000_000:
                self._send(413, _page("Error", "<p>Request too large.</p>"))
                return
            try:
                form = parse_qs(
                    self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._send(400, _page(
                    "Error", "<p>Request body is not valid UTF-8.</p>"))
                return
            token = (form.get("csrf") or [""])[0]
            if not secrets.compare_digest(token, _CSRF_TOKEN):
                self._send(403, _page("Forbidden",
                                      "<p>Invalid CSRF token.</p>"))
                return
            try:
                if path == "/clients":
                    service.add_client(
                        (form.get("name") or [""])[0],
                        email=(form.get("email") or [""])[0],
                        phone=(form.get("phone") or [""])[0])
                    self._send(200, render_clients(service))
                elif path == "/appointments":
                    service.book_appointment(
                        _int_form(form, "client_id"),
                        _int_form(form, "barber_id"),
                        _int_form(form, "service_id"),
                        (form.get("starts_at") or [""])[0],
                        chair_id=_int_form(form, "chair_id",
                                           required=False))
                    self._send(200, render_appointments(service))
                elif path == "/walkins":
                    service.add_walkin(
                        _int_form(form, "service_id"),
                        client_name=(form.get("client_name") or [""])[0])
                    self._send(200, render_walkins(service))
                elif path == "/chairs/sanitation":
                    service.log_sanitation(_int_form(form, "chair_id"))
                    self._send(200, render_chairs(service))
                else:
                    self._send(404, _page("Not found", "<p>Not found.</p>"))
            except BarberError as exc:
                self._send(400, _page("Error", f"<p>{_esc(exc)}</p>"))
            except Exception:
                self._send(500, _page("Error",
                                      "<p>Internal error.</p>"))

    return Handler


def serve(service, host="127.0.0.1", port=8767, open_browser=False):
    if isinstance(port, bool) or not isinstance(port, int) or \
            not (1 <= port <= 65535):
        raise BarberError(f"invalid port {port!r} (must be 1-65535)")
    if host != "127.0.0.1":
        raise BarberError(
            "BarberDesk Pro dashboard binds 127.0.0.1 only; refusing "
            f"to expose shop data on {host!r}")
    server = ThreadingHTTPServer((host, port), make_handler(service))
    url = f"http://127.0.0.1:{port}/"
    print(f"BarberDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return url
