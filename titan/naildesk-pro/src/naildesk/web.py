"""Local web dashboard: http.server, escaped output, no external assets.

Binds to 127.0.0.1 by default and rejects non-local Host headers, so
DNS rebinding cannot read client/medical pages through the operator's
browser. Binding a non-loopback address requires an explicit
acknowledgement because the dashboard has no login. Read-only pages
plus a small set of POST actions (add client, resolve incident) that
go through the same service rules as the CLI. POSTs require a
per-process CSRF token embedded in the forms (and a same-origin
Origin header when present), so a random website cannot drive the
dashboard with a cross-site form post. Successful POSTs redirect
(303) so a browser refresh does not resubmit.
"""
from __future__ import annotations

import html
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .domain import format_money
from .errors import NailError, ValidationError
from .reports import Reports

_MAX_POST_BYTES = 65536
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_CSS = ("body{font-family:system-ui,sans-serif;margin:2rem;color:#1c1917;"
        "background:#fdf7f9}table{border-collapse:collapse;background:#fff}"
        "th,td{border:1px solid #e7d6dd;padding:.4rem .7rem;text-align:left}"
        "h1{font-size:1.4rem}nav a{margin-right:1rem}.card{display:inline-block;"
        "background:#fff;border:1px solid #e7d6dd;border-radius:.5rem;"
        "padding:1rem;margin:.3rem;min-width:9rem}.num{font-size:1.3rem;"
        "font-weight:700}.err{color:#b91c1c}")


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _page(title, body):
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            f"<title>{_esc(title)} - NailDesk Pro</title>"
            f"<style>{_CSS}</style></head><body>"
            "<nav><a href='/'>Dashboard</a><a href='/clients'>Clients</a>"
            "<a href='/technicians'>Technicians</a>"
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
        ("Clients", summary["clients"]),
        ("Technicians", summary["technicians"]),
        ("Scheduled", summary["appointments_scheduled"]),
        ("Completed", summary["appointments_completed"]),
        ("No-shows", summary["appointments_no_show"]),
        ("Waitlist", summary["waitlist_waiting"]),
        ("Collected", format_money(summary["collected_cents"], currency)),
        ("Outstanding",
         format_money(summary["outstanding_cents"], currency)),
        ("Deposits held",
         format_money(summary["deposits_held_cents"], currency)),
        ("Membership liability",
         format_money(summary["membership_liability_cents"], currency)),
        ("Low stock", summary["low_stock_items"]),
        ("Expired products", summary["expired_products"]),
        ("Open incidents", summary["incidents_open"]),
    ]
    body = "".join(
        f"<div class='card'><div class='num'>{_esc(v)}</div>{_esc(k)}</div>"
        for k, v in cards)
    compliance = reports.compliance(7)
    if compliance["blocked_stations"]:
        rows = [[s["name"], "; ".join(s["problems"])]
                for s in compliance["blocked_stations"]]
        body += ("<h2>Blocked stations</h2>"
                 + _table(["Station", "Problems"], rows))
    return _page(summary["business_name"], body)


def render_clients(service, csrf_token=""):
    rows = [[c["id"], c["name"], c["email"], c["phone"],
             c["date_of_birth"], c["allergies"], c["medical_flags"],
             c["preferred_shape"], c["consent_expires_on"]]
            for c in service.list_clients()]
    form = ("<h2>Add client</h2><form method='post' action='/clients'>"
            + _csrf_field(csrf_token) +
            "<input name='name' placeholder='Name' required> "
            "<input name='email' placeholder='Email'> "
            "<input name='date_of_birth' placeholder='YYYY-MM-DD'> "
            "<button type='submit'>Add</button></form>")
    return _page("Clients", _table(
        ["ID", "Name", "Email", "Phone", "DOB", "Allergies",
         "Medical flags", "Shape", "Consent expires"], rows) + form)


def render_technicians(service):
    rows = []
    for tech in service.list_technicians():
        status = service.technician_certification_status(tech)
        rows.append([tech["id"], tech["name"], tech["skills"],
                     tech["license_expires_on"],
                     tech["hygiene_cert_expires_on"],
                     "valid" if status["valid"] else "EXPIRED"])
    return _page("Technicians", _table(
        ["ID", "Name", "Skills", "License expires", "Hygiene expires",
         "Certification"], rows))


def render_appointments(service):
    clients = {c["id"]: c["name"] for c in service.list_clients()}
    techs = {t["id"]: t["name"] for t in service.list_technicians()}
    services = {s["id"]: s["name"] for s in service.list_services()}
    rows = [[a["id"], a["starts_at"], a["ends_at"],
             clients.get(a["client_id"], a["client_id"]),
             techs.get(a["technician_id"], a["technician_id"]),
             services.get(a["service_id"], a["service_id"]),
             a["status"], a["deposit_paid_cents"],
             a["deposit_required_cents"]]
            for a in service.list_appointments()]
    return _page("Appointments", _table(
        ["ID", "Starts", "Ends", "Client", "Technician", "Service",
         "Status", "Deposit paid (cents)", "Deposit due (cents)"], rows))


def render_inventory(service):
    rows = [[p["sku"], p["name"], p["category"], p["brand"], p["color"],
             p["lot"], p["expires_on"], p["stock_qty"],
             p["low_stock_threshold"]]
            for p in service.list_products()]
    return _page("Inventory", _table(
        ["SKU", "Name", "Category", "Brand", "Color", "Lot", "Expires",
         "Stock", "Low at"], rows))


def render_compliance(service, csrf_token=""):
    data = Reports(service).compliance(30)
    body = "<h2>Blocked stations</h2>" + _table(
        ["Station", "Problems"],
        [[s["name"], "; ".join(s["problems"])]
         for s in data["blocked_stations"]])
    body += "<h2>Expiring consents (30 days)</h2>" + _table(
        ["Client", "Consent expires"],
        [[c["name"], c["consent_expires_on"]]
         for c in data["expiring_consents"]])
    body += "<h2>Expiring certifications (30 days)</h2>" + _table(
        ["Technician", "Field", "Expires"],
        [[c["name"], c["field"], c["expires_on"]]
         for c in data["expiring_certifications"]])
    body += "<h2>Expired products</h2>" + _table(
        ["SKU", "Name", "Lot", "Expired"],
        [[p["sku"], p["name"], p["lot"], p["expires_on"]]
         for p in data["expired_products"]])
    incidents = service.list_incidents(unresolved_only=True)
    if incidents:
        # Data cells are always escaped; only the Resolve button
        # cell (built here, never from stored text) is raw HTML.
        body_rows = ""
        for incident in incidents:
            button = (f"<form method='post' action='/incidents/resolve'>"
                      f"{_csrf_field(csrf_token)}"
                      f"<input type='hidden' name='id' "
                      f"value='{_esc(incident['id'])}'>"
                      f"<button type='submit'>Resolve</button></form>")
            body_rows += (
                f"<tr><td>{_esc(incident['occurred_on'])}</td>"
                f"<td>{_esc(incident['severity'])}</td>"
                f"<td>{_esc(incident['description'])}</td>"
                f"<td>{button}</td></tr>")
        head = "".join(f"<th>{_esc(h)}</th>"
                       for h in ["Date", "Severity", "Description", ""])
        body += (f"<h2>Open incidents</h2><table><tr>{head}</tr>"
                 f"{body_rows}</table>")
    return _page("Compliance", body)


def render_reports(service):
    reports = Reports(service)
    summary = reports.summary()
    currency = summary["currency"]
    revenue = reports.revenue()
    no_show = reports.no_show_rate()
    rebooking = reports.rebooking_rate()
    rows = [
        ["Collected (all time)",
         format_money(summary["collected_cents"], currency)],
        ["Invoiced (all time)",
         format_money(revenue["invoiced_cents"], currency)],
        ["VAT invoiced", format_money(revenue["vat_cents"], currency)],
        ["Forfeited deposits",
         format_money(summary["forfeited_deposits_cents"], currency)],
        ["Membership liability",
         format_money(summary["membership_liability_cents"], currency)],
        ["Gift-card liability",
         format_money(summary["gift_card_liability_cents"], currency)],
        ["No-show rate",
         f"{no_show['no_show']['n']}/{no_show['no_show']['N']}"],
        ["Rebooking rate",
         f"{rebooking['rebooked']['n']}/{rebooking['rebooked']['N']}"],
    ]
    return _page("Reports", _table(["Metric", "Value"], rows))


def _host_allowed(host_header, allowed_hosts):
    """True if the Host header names an allowed host (any port).

    ``allowed_hosts=None`` disables the check (only used when the
    operator explicitly acknowledged a non-loopback bind).
    """
    if allowed_hosts is None:
        return True
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):  # [::1]:8767
        host = host[1:].split("]", 1)[0]
    else:
        host = host.split(":", 1)[0]
    return host in allowed_hosts


def make_handler(service, allowed_hosts=_LOOPBACK_HOSTS):
    csrf_token = secrets.token_hex(16)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep console quiet
            pass

        def _send(self, code, body,
                  content_type="text/html; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'unsafe-inline'; "
                "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def _check_host(self):
            if _host_allowed(self.headers.get("Host", ""),
                             allowed_hosts):
                return True
            self._send(403, _page(
                "Error", "<p class='err'>Host not allowed.</p>"))
            return False

        def _redirect(self, location):
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if not self._check_host():
                return
            path = urlparse(self.path).path
            pages = {
                "/": lambda: render_dashboard(service, csrf_token),
                "/clients": lambda: render_clients(service, csrf_token),
                "/technicians": lambda: render_technicians(service),
                "/appointments": lambda: render_appointments(service),
                "/inventory": lambda: render_inventory(service),
                "/compliance": lambda: render_compliance(service,
                                                          csrf_token),
                "/reports": lambda: render_reports(service),
            }
            if path not in pages:
                self._send(404, _page("Not found",
                                      "<p class='err'>Not found.</p>"))
                return
            try:
                self._send(200, pages[path]())
            except NailError as exc:
                self._send(400, _page("Error",
                                      f"<p class='err'>{_esc(exc)}</p>"))

        def do_POST(self):
            if not self._check_host():
                return
            path = urlparse(self.path).path
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0:
                self._send(400, _page(
                    "Error", "<p class='err'>Bad Content-Length.</p>"))
                return
            if length > _MAX_POST_BYTES:
                self._send(413, _page("Error",
                                      "<p class='err'>Too large.</p>"))
                return
            raw = self.rfile.read(length).decode("utf-8", "replace")
            form = {k: v[0] for k, v in parse_qs(raw).items()}
            origin = self.headers.get("Origin", "")
            host = self.headers.get("Host", "")
            if origin:
                parsed = urlparse(origin)
                if parsed.scheme != "http" \
                        or parsed.netloc.lower() != host.lower():
                    self._send(403, _page(
                        "Error",
                        "<p class='err'>Cross-origin POST refused.</p>"))
                    return
            if not secrets.compare_digest(form.get("csrf_token", ""),
                                          csrf_token):
                self._send(403, _page(
                    "Error", "<p class='err'>Bad CSRF token.</p>"))
                return
            try:
                if path == "/clients":
                    service.add_client(
                        form.get("name", ""), email=form.get("email", ""),
                        date_of_birth=form.get("date_of_birth", ""))
                    self._redirect("/clients")
                elif path == "/incidents/resolve":
                    service.resolve_incident(int(form.get("id", "0")))
                    self._redirect("/compliance")
                else:
                    self._send(404, _page(
                        "Not found", "<p class='err'>Not found.</p>"))
            except (NailError, ValueError) as exc:
                self._send(400, _page("Error",
                                      f"<p class='err'>{_esc(exc)}</p>"))

    Handler.csrf_token = csrf_token
    return Handler


def serve(service, host="127.0.0.1", port=8767, open_browser=False,
          allow_remote=False):
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 1 <= port <= 65535:
        raise ValidationError("port must be an integer in 1..65535")
    loopback = host.lower() in _LOOPBACK_HOSTS
    if not loopback and not allow_remote:
        raise ValidationError(
            f"refusing to bind {host}: the dashboard has no login and "
            "shows client/medical data. Pass --allow-remote only on a "
            "trusted network if you accept that exposure.")
    handler = make_handler(
        service, allowed_hosts=_LOOPBACK_HOSTS if loopback else None)
    server = ThreadingHTTPServer((host, port), handler)
    url = f"http://{host}:{server.server_address[1]}/"
    print(f"NailDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if not loopback:
        print("WARNING: dashboard is reachable beyond this computer "
              "with no login; anyone who can reach it can read "
              "client/medical data and use its forms.")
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
