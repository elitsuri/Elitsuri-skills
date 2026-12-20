"""Read-only localhost dashboard for SpaDesk Pro.

Standard-library HTTP server, no external assets, no POST handling
(405), and every dynamic value is HTML-escaped. Binds to 127.0.0.1
by default; the data never leaves the machine.
"""
from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import domain as d
from .reports import Reports

_CSS = """
body{font-family:system-ui,sans-serif;margin:2rem;background:#f6f3ef;
color:#223}
h1{font-size:1.5rem} h2{font-size:1.1rem;margin-top:2rem}
.cards{display:flex;flex-wrap:wrap;gap:1rem}
.card{background:#fff;border-radius:10px;padding:1rem 1.25rem;
box-shadow:0 1px 4px rgba(0,0,0,.08);min-width:150px}
.card b{display:block;font-size:1.4rem}
table{border-collapse:collapse;background:#fff;border-radius:10px;
overflow:hidden}
td,th{padding:.45rem .8rem;border-bottom:1px solid #eee;
text-align:left}
.muted{color:#778}
"""


def _esc(value):
    return html.escape(str(value), quote=True)


def render_dashboard(service, now=None):
    reports = Reports(service)
    summary = reports.summary(now=now)
    currency = service.get_settings()["currency"]
    money = lambda cents: _esc(d.format_cents(cents, currency))  # noqa: E731
    cards = [
        ("Active clients", summary["clients_active"]),
        ("Therapists", summary["therapists_active"]),
        ("Appointments today", summary["appointments_today"]),
        ("Upcoming", summary["appointments_upcoming"]),
        ("Waitlist", summary["waitlist_waiting"]),
        ("Open balances", money(summary["open_invoice_balance_cents"])),
        ("Credits outstanding", summary["package_credits_outstanding"]),
        ("Gift-card liability",
         money(summary["gift_card_liability_cents"])),
        ("Low-stock products", summary["low_stock_products"]),
    ]
    cards_html = "".join(
        f'<div class="card"><b>{_esc(value)}</b>{_esc(label)}</div>'
        for label, value in cards)
    clients = {c["id"]: c["name"] for c in service.list_clients()}
    therapists = {t["id"]: t["name"]
                  for t in service.list_therapists()}
    services = {s["id"]: s["name"] for s in service.list_services()}
    rooms = {r["id"]: r["name"] for r in service.list_rooms()}
    now_dt = service._now(now)
    upcoming = [a for a in service.list_appointments()
                if a["status"] == "checked_in"
                or (a["status"] == "booked"
                    and a["starts_at"] >= d.fmt_dt(now_dt))][:25]
    rows = "".join(
        "<tr>"
        f"<td>{_esc(a['starts_at'].replace('T', ' ')[:16])}</td>"
        f"<td>{_esc(clients.get(a['client_id'], a['client_id']))}</td>"
        f"<td>{_esc(services.get(a['service_id'], a['service_id']))}</td>"
        f"<td>{_esc(therapists.get(a['therapist_id'], ''))}</td>"
        f"<td>{_esc(rooms.get(a['room_id'], ''))}</td>"
        f"<td>{_esc(a['status'])}</td>"
        "</tr>" for a in upcoming)
    if not rows:
        rows = '<tr><td colspan="6" class="muted">' \
               "No upcoming appointments.</td></tr>"
    low = reports.retail(now=now)["low_stock"]
    low_html = "".join(
        f"<li>{_esc(p['name'])} ({_esc(p['sku'])}): "
        f"{_esc(p['stock'])} left</li>" for p in low) or \
        '<li class="muted">Nothing low.</li>'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(summary['spa_name'])} — SpaDesk Pro</title>
<style>{_CSS}</style></head><body>
<h1>{_esc(summary['spa_name'])}</h1>
<p class="muted">SpaDesk Pro dashboard · as of
{_esc(summary['as_of'].replace('T', ' '))} · read-only</p>
<div class="cards">{cards_html}</div>
<h2>Upcoming appointments</h2>
<table><tr><th>Starts</th><th>Client</th><th>Treatment</th>
<th>Therapist</th><th>Room</th><th>Status</th></tr>{rows}</table>
<h2>Low stock</h2><ul>{low_html}</ul>
</body></html>"""


def make_handler(service):
    reports = Reports(service)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console quiet
            pass

        def _send(self, code, body, content_type):
            payload = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            path = urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    self._send(200, render_dashboard(service),
                               "text/html; charset=utf-8")
                elif path == "/api/summary":
                    self._send(200, json.dumps(reports.summary()),
                               "application/json")
                elif path == "/api/appointments":
                    # Notes are private client detail; the API
                    # never exposes them.
                    appts = [{k: v for k, v in a.items()
                              if k != "notes"}
                             for a in service.list_appointments()]
                    self._send(200, json.dumps(appts),
                               "application/json")
                elif path == "/api/waitlist":
                    self._send(200, json.dumps(service.list_waitlist()),
                               "application/json")
                else:
                    self._send(404, json.dumps({"error": "not found"}),
                               "application/json")
            except Exception:  # never leak internals
                self._send(500, json.dumps(
                    {"error": "internal error"}),
                    "application/json")

        def _method_not_allowed(self):
            self._send(405, json.dumps(
                {"error": "dashboard is read-only"}),
                "application/json")

        def do_HEAD(self):
            payload = json.dumps(
                {"error": "dashboard is read-only"}).encode("utf-8")
            self.send_response(405)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()  # HEAD responses carry no body

        do_POST = _method_not_allowed
        do_PUT = _method_not_allowed
        do_DELETE = _method_not_allowed
        do_PATCH = _method_not_allowed
        do_OPTIONS = _method_not_allowed

    return Handler


def serve(service, host="127.0.0.1", port=8765):
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"WARNING: binding to {host} exposes the dashboard "
              "(client names, appointments, balances) to your "
              "network. SpaDesk Pro is designed for localhost "
              "only.")
    server = ThreadingHTTPServer((host, port), make_handler(service))
    print(f"SpaDesk Pro dashboard at http://{host}:{port}/ "
          "(Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
