"""Local web dashboard: http.server, escaped output, no external assets.

Binds to 127.0.0.1 by default. Read-only pages plus a small set of
POST actions (add client, complete follow-up) that go through the
same service rules as the CLI. POSTs require a per-process CSRF
token embedded in the forms (and a same-origin Origin header when
present), so a random website cannot drive the dashboard with a
cross-site form post. Successful POSTs redirect (303) so a browser
refresh does not resubmit.
"""
from __future__ import annotations

import html
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_MAX_POST_BYTES = 65536

from .domain import format_money
from .errors import TattooError
from .reports import Reports

_CSS = ("body{font-family:system-ui,sans-serif;margin:2rem;color:#1c1917;"
        "background:#fafaf9}table{border-collapse:collapse;background:#fff}"
        "th,td{border:1px solid #d6d3d1;padding:.4rem .7rem;text-align:left}"
        "h1{font-size:1.4rem}nav a{margin-right:1rem}.card{display:inline-block;"
        "background:#fff;border:1px solid #d6d3d1;border-radius:.5rem;"
        "padding:1rem;margin:.3rem;min-width:9rem}.num{font-size:1.3rem;"
        "font-weight:700}.err{color:#b91c1c}")


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _page(title, body):
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            f"<title>{_esc(title)} - TattooDesk Pro</title>"
            f"<style>{_CSS}</style></head><body>"
            "<nav><a href='/'>Dashboard</a><a href='/clients'>Clients</a>"
            "<a href='/artists'>Artists</a>"
            "<a href='/appointments'>Appointments</a>"
            "<a href='/inventory'>Inventory</a>"
            "<a href='/compliance'>Compliance</a>"
            "<a href='/reports'>Reports</a></nav>"
            f"<h1>{_esc(title)}</h1>{body}</body></html>")


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row)
                   + "</tr>" for row in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def _csrf_field(token):
    return (f"<input type='hidden' name='csrf_token' "
            f"value='{_esc(token)}'>") if token else ""


def render_dashboard(service, csrf_token=""):
    reports = Reports(service)
    summary = reports.summary()
    currency = summary["currency"]
    cards = [
        ("Clients", summary["clients"]), ("Artists", summary["artists"]),
        ("Scheduled", summary["appointments_scheduled"]),
        ("Completed", summary["appointments_completed"]),
        ("Collected", format_money(summary["collected_cents"], currency)),
        ("Outstanding", format_money(summary["outstanding_cents"], currency)),
        ("Deposits held", format_money(summary["deposits_held_cents"], currency)),
        ("Low stock", summary["low_stock_items"]),
        ("Follow-ups pending", summary["followups_pending"]),
        ("Open incidents", summary["incidents_open"]),
    ]
    body = "".join(
        f"<div class='card'><div class='num'>{_esc(v)}</div>{_esc(k)}</div>"
        for k, v in cards)
    due = reports.followups_due(7)["due"]
    if due:
        rows = []
        for d in due:
            button = (f"<form method='post' action='/followups/complete'>"
                      f"{_csrf_field(csrf_token)}"
                      f"<input type='hidden' name='id' value='{d['id']}'>"
                      f"<button type='submit'>Complete</button></form>")
            rows.append([d["due_on"], d["client_name"], d["kind"],
                         "yes" if d["overdue"] else "", button])
        head = "".join(f"<th>{_esc(h)}</th>" for h in
                       ["Due", "Client", "Kind", "Overdue", ""])
        body_rows = "".join(
            "<tr>" + "".join(
                f"<td>{c if c.startswith('<form') else _esc(c)}</td>"
                for c in row) + "</tr>" for row in rows)
        body += ("<h2>Healing follow-ups due</h2>"
                 f"<table><tr>{head}</tr>{body_rows}</table>")
    return _page(summary["business_name"], body)


def render_clients(service, csrf_token=""):
    rows = [[c["id"], c["name"], c["email"], c["phone"], c["date_of_birth"],
             c["medical_flags"], "yes" if c["id_verified"] else "no",
             c["consent_expires_on"]] for c in service.list_clients()]
    form = ("<h2>Add client</h2><form method='post' action='/clients'>"
            + _csrf_field(csrf_token) +
            "<input name='name' placeholder='Name' required> "
            "<input name='email' placeholder='Email'> "
            "<input name='date_of_birth' placeholder='YYYY-MM-DD'> "
            "<button type='submit'>Add</button></form>")
    return _page("Clients", _table(
        ["ID", "Name", "Email", "Phone", "DOB", "Medical flags",
         "ID verified", "Consent expires"], rows) + form)


def render_artists(service):
    rows = []
    for a in service.list_artists():
        status = service.artist_certification_status(a)
        rows.append([a["id"], a["name"], a["role"], a["specialties"],
                     a["piercing_types"], status["license"],
                     status["bloodborne"], status["first_aid"]])
    return _page("Artists", _table(
        ["ID", "Name", "Role", "Styles", "Piercing", "License",
         "Bloodborne", "First aid"], rows))


def render_appointments(service):
    clients = {c["id"]: c["name"] for c in service.list_clients()}
    artists = {a["id"]: a["name"] for a in service.list_artists()}
    services = {s["id"]: s["name"] for s in service.list_services()}
    rows = [[a["id"], a["starts_at"], clients.get(a["client_id"], ""),
             artists.get(a["artist_id"], ""), services.get(a["service_id"], ""),
             a["status"], a["design_status"],
             f"{a['deposit_paid_cents']}/{a['deposit_required_cents']}"]
            for a in service.list_appointments()]
    return _page("Appointments", _table(
        ["ID", "Starts", "Client", "Artist", "Service", "Status",
         "Design", "Deposit paid/due (cents)"], rows))


def render_inventory(service):
    report = Reports(service).inventory()
    rows = [[p["sku"], p["name"], p["category"], p["material"], p["gauge"],
             "yes" if p["sterilized"] else "no", p["stock_qty"],
             p["price_cents"]] for p in report["products"]]
    return _page("Inventory", _table(
        ["SKU", "Name", "Category", "Material", "Gauge", "Sterilized",
         "Stock", "Price (cents)"], rows))


def render_compliance(service):
    report = Reports(service).compliance()
    body = "<h2>Stations</h2>" + _table(
        ["Station", "OK", "Reason", "Spore due", "Sterilization due"],
        [[s["station"], "yes" if s["ok"] else "BLOCKED", s["reason"],
          s["spore_due_on"], s["sterilization_due_on"]]
         for s in report["stations"]])
    body += "<h2>Expired or missing</h2>" + _table(
        ["Type", "Name", "Expires"],
        [[i["type"], i["name"], i["expires_on"]]
         for i in report["expired_or_missing"]])
    body += "<h2>Expiring soon</h2>" + _table(
        ["Type", "Name", "Expires"],
        [[i["type"], i["name"], i["expires_on"]]
         for i in report["expiring_soon"]])
    return _page("Compliance", body)


def render_reports(service):
    reports = Reports(service)
    data = {"summary": reports.summary(), "revenue": reports.revenue(),
            "no_show_rate": reports.no_show_rate(),
            "service_mix": reports.service_mix(),
            "commission_payroll": reports.commission_payroll()}
    return _page("Reports", "<pre>" + _esc(json.dumps(data, indent=1))
                 + "</pre>")


_ROUTES = {"/": render_dashboard, "/clients": render_clients,
           "/artists": render_artists, "/appointments": render_appointments,
           "/inventory": render_inventory, "/compliance": render_compliance,
           "/reports": render_reports}


def make_handler(service):
    csrf_token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep console quiet
            pass

        def _send(self, code, body, content_type="text/html; charset=utf-8",
                  headers=None):
            payload = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(payload)

        def _redirect(self, location):
            self._send(303, "", headers={"Location": location})

        def do_GET(self):
            path = urlparse(self.path).path
            renderer = _ROUTES.get(path)
            if renderer is None:
                self._send(404, _page("Not found", "<p class='err'>404</p>"))
                return
            try:
                if path == "/":
                    body = render_dashboard(service, csrf_token)
                elif path == "/clients":
                    body = render_clients(service, csrf_token)
                else:
                    body = renderer(service)
                self._send(200, body)
            except TattooError as exc:
                self._send(400, _page("Error",
                                      f"<p class='err'>{_esc(exc)}</p>"))

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                # Validate framing inside the try: a malformed
                # Content-Length or body must be a clean 400, never
                # a crashed handler or a blocking read.
                raw_length = self.headers.get("Content-Length") or "0"
                try:
                    length = int(raw_length)
                except ValueError:
                    raise ValueError("bad Content-Length") from None
                if not 0 <= length <= _MAX_POST_BYTES:
                    raise ValueError("bad Content-Length")
                form = {k: v[0] for k, v in parse_qs(
                    self.rfile.read(length).decode("utf-8")).items()}
                # CSRF: same-origin Origin (when sent) + per-process
                # token embedded in our own forms.
                origin = self.headers.get("Origin")
                if origin:
                    origin_host = urlparse(origin).netloc
                    if origin_host != (self.headers.get("Host") or ""):
                        self._send(403, _page(
                            "Forbidden",
                            "<p class='err'>cross-origin POST rejected</p>"))
                        return
                if not secrets.compare_digest(
                        form.get("csrf_token", ""), csrf_token):
                    self._send(403, _page(
                        "Forbidden",
                        "<p class='err'>missing or bad CSRF token</p>"))
                    return
                if path == "/clients":
                    service.add_client(
                        form.get("name", ""), email=form.get("email", ""),
                        date_of_birth=form.get("date_of_birth", ""))
                    self._redirect("/clients")
                elif path == "/followups/complete":
                    service.complete_followup(int(form["id"]))
                    self._redirect("/")
                else:
                    self._send(404, _page("Not found", "<p class='err'>404</p>"))
            except (TattooError, ValueError, KeyError,
                    UnicodeDecodeError) as exc:
                self._send(400, _page("Error",
                                      f"<p class='err'>{_esc(exc)}</p>"))

    return Handler


def serve(service, host="127.0.0.1", port=8766):
    server = ThreadingHTTPServer((host, port), make_handler(service))
    print(f"TattooDesk Pro dashboard at http://{host}:{port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
