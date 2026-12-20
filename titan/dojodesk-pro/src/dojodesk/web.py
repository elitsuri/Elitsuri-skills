"""Localhost dashboard for DojoDesk Pro (stdlib http.server).

Bound to 127.0.0.1 only, Host header checked (DNS-rebinding guard),
all dynamic HTML output escaped. The Setup page provides POST forms
for creating core entities and day-to-day actions; forms carry a
per-server token so other local pages cannot submit them (CSRF).
"""
from __future__ import annotations

import hmac
import html
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .domain import DISCIPLINES, RANKS, SURFACES, format_cents
from .errors import DojoError, ValidationError
from .reports import Reports


def _esc(value):
    return html.escape(str(value), quote=True)


def _page(title, body):
    return ("<!DOCTYPE html><html lang=\"en\"><head><meta charset="
            "\"utf-8\"><title>" + _esc(title) + "</title><style>"
            "body{font-family:system-ui,sans-serif;margin:2rem;"
            "color:#1a1a1a}table{border-collapse:collapse}"
            "td,th{border:1px solid #ccc;padding:.35rem .6rem;"
            "text-align:left}nav a{margin-right:1rem}"
            "fieldset{margin:1rem 0}label{display:block;margin:.3rem 0}"
            "</style></head>"
            "<body><nav><a href=\"/\">Dashboard</a>"
            "<a href=\"/students\">Students</a>"
            "<a href=\"/sessions\">Sessions</a>"
            "<a href=\"/setup\">Setup &amp; actions</a>"
            "<a href=\"/reports\">Reports</a></nav>"
            "<h1>" + _esc(title) + "</h1>" + body + "</body></html>")


def render_dashboard(service):
    reports = Reports(service)
    summary = reports.summary()
    settings = service.get_settings()
    currency = settings.get("currency", "USD")
    rows = [
        ("Active students", summary["students_active"]),
        ("Active instructors", summary["instructors_active"]),
        ("Scheduled sessions", summary["sessions_scheduled"]),
        ("Collected this month",
         format_cents(summary["revenue_month"]["collected_cents"],
                      currency)),
        ("Outstanding balances (all-time)",
         format_cents(summary["revenue_month"]["outstanding_cents"],
                      currency)),
        ("Open equipment loans", summary["open_loans"]),
        ("Incidents logged", summary["incidents_total"]),
    ]
    body = "<table>" + "".join(
        f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>"
        for k, v in rows) + "</table>"
    body += ("<p>Use <a href=\"/setup\">Setup &amp; actions</a> to add "
             "instructors, areas, class types, plans, sessions, "
             "students and products, or to book and check in.</p>")
    expiring = summary["expiring_30d"]["waivers"]
    if expiring:
        body += "<h2>Waivers expiring within 30 days</h2><ul>" + \
            "".join(f"<li>{_esc(w['name'])} — {_esc(w['expires_on'])}"
                    "</li>" for w in expiring) + "</ul>"
    return _page(settings.get("business_name", "DojoDesk Pro"), body)


def render_students(service):
    rows = "".join(
        f"<tr><td>{_esc(s['id'])}</td><td>{_esc(s['name'])}</td>"
        f"<td>{_esc(s['discipline'])}</td><td>{_esc(s['rank'])}</td>"
        f"<td>{_esc(s['status'])}</td>"
        f"<td>{_esc(s['waiver_expires_on'])}</td></tr>"
        for s in service.list_students())
    return _page("Students",
                 "<table><tr><th>ID</th><th>Name</th>"
                 "<th>Discipline</th><th>Rank</th><th>Status</th>"
                 "<th>Waiver expires</th></tr>" + rows + "</table>")


def render_sessions(service):
    rows = "".join(
        f"<tr><td>{_esc(s['id'])}</td><td>{_esc(s['title'])}</td>"
        f"<td>{_esc(s['kind'])}</td><td>{_esc(s['starts_at'])}</td>"
        f"<td>{_esc(s['booked'])}/{_esc(s['capacity'])}</td>"
        f"<td>{_esc(s['status'])}</td></tr>"
        for s in service.list_sessions())
    return _page("Sessions",
                 "<table><tr><th>ID</th><th>Title</th><th>Kind</th>"
                 "<th>Starts</th><th>Booked</th><th>Status</th></tr>"
                 + rows + "</table>")


def render_reports(service):
    reports = Reports(service)
    data = {"retention": reports.retention(),
            "rank_distribution": reports.rank_distribution(),
            "grading": reports.grading()}
    body = "<pre>" + _esc(json.dumps(data, indent=2)) + "</pre>"
    return _page("Reports", body)


def _options(values):
    return "".join(f"<option value=\"{_esc(v)}\">{_esc(v)}</option>"
                   for v in values)


# (field, label, kind) -- kind: text, int, date, datetime, checkbox,
# or ("select", values). Money fields are integer cents.
_FORMS = {
    "instructor": ("Add instructor", [
        ("name", "Name", "text"),
        ("disciplines", "Disciplines (comma-separated)", "text"),
        ("email", "Email", "text"), ("phone", "Phone", "text"),
        ("rank", "Rank", ("select", RANKS)),
        ("per_class_fee_cents", "Per-class fee (cents)", "int"),
        ("revenue_share_bps", "Revenue share (basis points)", "int"),
    ]),
    "area": ("Add training area", [
        ("name", "Name", "text"),
        ("surface", "Surface", ("select", SURFACES)),
        ("capacity", "Capacity", "int"),
    ]),
    "class-type": ("Add class type", [
        ("name", "Name", "text"),
        ("discipline", "Discipline", ("select", DISCIPLINES)),
        ("duration_minutes", "Duration (minutes)", "int"),
        ("price_cents", "Pay-per-class price (cents)", "int"),
        ("credit_cost", "Credit cost", "int"),
        ("min_rank", "Minimum rank (blank = none)", "text"),
        ("min_age", "Minimum age (0 = none)", "int"),
        ("max_age", "Maximum age (0 = none)", "int"),
        ("is_sparring", "Sparring", "checkbox"),
        ("is_weapons", "Weapons", "checkbox"),
        ("is_throws", "Throws", "checkbox"),
        ("is_grappling", "Grappling", "checkbox"),
    ]),
    "plan": ("Add plan", [
        ("name", "Name", "text"),
        ("kind", "Kind", ("select", ("pack", "membership"))),
        ("credits", "Credits (pack only; 0 for membership)", "int"),
        ("price_cents", "Price (cents)", "int"),
        ("valid_days", "Valid days", "int"),
        ("freeze_allowance_days", "Freeze allowance days", "int"),
    ]),
    "session": ("Schedule session", [
        ("class_type_id", "Class type ID", "int"),
        ("instructor_id", "Instructor ID", "int"),
        ("area_id", "Area ID", "int"),
        ("starts_at", "Starts at (e.g. 2026-02-03T18:00)", "text"),
        ("capacity", "Capacity (blank = area capacity)", "int"),
    ]),
    "student": ("Add student", [
        ("name", "Name", "text"), ("email", "Email", "text"),
        ("phone", "Phone", "text"),
        ("date_of_birth", "Date of birth", "date"),
        ("discipline", "Discipline", ("select", DISCIPLINES)),
        ("rank", "Rank", ("select", RANKS)),
        ("guardian_name", "Guardian name (minors)", "text"),
        ("guardian_phone", "Guardian phone", "text"),
        ("guardian_email", "Guardian email", "text"),
        ("waiver_expires_on", "Waiver expires", "date"),
        ("medical_expires_on", "Medical expires", "date"),
        ("protective_gear", "Protective gear on file", "checkbox"),
    ]),
    "product": ("Add product", [
        ("sku", "SKU", "text"), ("name", "Name", "text"),
        ("price_cents", "Price (cents)", "int"),
        ("stock", "Stock", "int"),
        ("category", "Category", ("select", (
            "gi", "uniform", "gloves", "gear", "weapon", "book",
            "other"))),
    ]),
    "equipment": ("Add equipment", [
        ("name", "Name", "text"), ("category", "Category", "text"),
        ("deposit_cents", "Deposit (cents)", "int"),
    ]),
    "exam": ("Create grading exam", [
        ("title", "Title", "text"),
        ("discipline", "Discipline", ("select", DISCIPLINES)),
        ("instructor_id", "Examiner ID", "int"),
        ("area_id", "Area ID (blank = none)", "int"),
        ("starts_at", "Starts at (e.g. 2026-03-01T10:00)", "text"),
        ("duration_minutes", "Duration (minutes)", "int"),
        ("fee_cents", "Fee (cents)", "int"),
        ("target_rank", "Target rank (blank = any next rank)",
         "text"),
        ("capacity", "Capacity", "int"),
    ]),
    "book": ("Book a session", [
        ("session_id", "Session ID", "int"),
        ("student_id", "Student ID", "int"),
        ("pay_per_class", "Pay per class (instead of credits)",
         "checkbox"),
    ]),
    "check-in": ("Check in", [
        ("booking_id", "Booking ID", "int"),
    ]),
    "cancel-booking": ("Cancel booking", [
        ("booking_id", "Booking ID", "int"),
    ]),
    "sell-membership": ("Sell membership / pack", [
        ("student_id", "Student ID", "int"),
        ("plan_id", "Plan ID", "int"),
    ]),
    "pay": ("Record payment", [
        ("invoice_id", "Invoice ID", "int"),
        ("amount_cents", "Amount (cents)", "int"),
        ("method", "Method", ("select", (
            "card", "cash", "transfer", "direct_debit", "other"))),
    ]),
    "sell-product": ("Sell product", [
        ("product_id", "Product ID", "int"),
        ("qty", "Quantity", "int"),
        ("student_id", "Student ID (blank = walk-in)", "int"),
    ]),
}


def render_setup(service, token):
    parts = ["<p>IDs are shown on the Students/Sessions pages and in "
             "the CLI list commands. Money is integer cents.</p>"]
    for key, (title, fields) in _FORMS.items():
        parts.append(f"<fieldset><legend>{_esc(title)}</legend>"
                     f"<form method=\"post\" "
                     f"action=\"/create/{_esc(key)}\">"
                     f"<input type=\"hidden\" name=\"_token\" "
                     f"value=\"{_esc(token)}\">")
        for name, label, kind in fields:
            if kind == "checkbox":
                parts.append(
                    f"<label><input type=\"checkbox\" "
                    f"name=\"{_esc(name)}\" value=\"1\"> "
                    f"{_esc(label)}</label>")
            elif isinstance(kind, tuple):
                parts.append(
                    f"<label>{_esc(label)} <select "
                    f"name=\"{_esc(name)}\">{_options(kind[1])}"
                    "</select></label>")
            else:
                input_type = "number" if kind == "int" else kind
                parts.append(
                    f"<label>{_esc(label)} <input "
                    f"type=\"{_esc(input_type)}\" "
                    f"name=\"{_esc(name)}\"></label>")
        parts.append("<button type=\"submit\">Submit</button>"
                     "</form></fieldset>")
    return _page("Setup & actions", "".join(parts))


def _form_values(form, fields):
    values = {}
    for name, _label, kind in fields:
        raw = form.get(name, [""])[0].strip()
        if kind == "checkbox":
            values[name] = raw in ("1", "true", "on")
        elif kind == "int":
            if raw == "":
                continue
            try:
                values[name] = int(raw)
            except ValueError:
                raise ValidationError(
                    f"{name} must be an integer") from None
        else:
            values[name] = raw
    return values


def _submit(service, key, values):
    if key == "instructor":
        values["disciplines"] = [
            d.strip() for d in values.pop("disciplines", "").split(",")
            if d.strip()]
        return service.add_instructor(**values)
    if key == "area":
        return service.add_area(**values)
    if key == "class-type":
        return service.add_class_type(**values)
    if key == "plan":
        return service.add_plan(**values)
    if key == "session":
        return service.create_session(**values)
    if key == "student":
        return service.add_student(**values)
    if key == "product":
        return service.add_product(**values)
    if key == "equipment":
        return service.add_equipment(**values)
    if key == "exam":
        return service.create_grading_exam(**values)
    if key == "book":
        pay_per_class = values.pop("pay_per_class", False)
        return service.book(use_credits=not pay_per_class, **values)
    if key == "check-in":
        return service.check_in(**values)
    if key == "cancel-booking":
        return service.cancel_booking(**values)
    if key == "sell-membership":
        return service.sell_membership(**values)
    if key == "pay":
        return service.record_payment(**values)
    if key == "sell-product":
        return service.sell_product(**values)
    raise ValidationError(f"unknown form: {key}")


def make_handler(service):
    token = secrets.token_hex(16)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep console quiet
            pass

        def _host_ok(self):
            host = (self.headers.get("Host") or "").strip().lower()
            hostname = host.rsplit(":", 1)[0].strip("[]")
            return hostname in ("127.0.0.1", "localhost", "::1")

        def _send(self, code, body, content_type="text/html",
                  head_only=False):
            payload = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type",
                             f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if not head_only:
                self.wfile.write(payload)

        def _route_get(self, head_only=False):
            if not self._host_ok():
                self._send(403, _page("Forbidden",
                                      "<p>Bad Host header.</p>"),
                           head_only=head_only)
                return
            path = urlparse(self.path).path
            try:
                if path == "/":
                    self._send(200, render_dashboard(service),
                               head_only=head_only)
                elif path == "/students":
                    self._send(200, render_students(service),
                               head_only=head_only)
                elif path == "/sessions":
                    self._send(200, render_sessions(service),
                               head_only=head_only)
                elif path == "/setup":
                    self._send(200, render_setup(service, token),
                               head_only=head_only)
                elif path == "/reports":
                    self._send(200, render_reports(service),
                               head_only=head_only)
                elif path == "/api/summary":
                    self._send(200, json.dumps(
                        Reports(service).summary(), default=str),
                        "application/json", head_only=head_only)
                elif path == "/health":
                    self._send(200, json.dumps({"status": "ok"}),
                               "application/json", head_only=head_only)
                else:
                    self._send(404, _page("Not found",
                                          "<p>Unknown page.</p>"),
                               head_only=head_only)
            except Exception as exc:  # never leak a stack trace
                self._send(500, _page("Error",
                                      f"<p>{_esc(type(exc).__name__)}</p>"),
                           head_only=head_only)

        def do_GET(self):
            self._route_get()

        def do_HEAD(self):
            self._route_get(head_only=True)

        def do_POST(self):
            if not self._host_ok():
                self._send(403, _page("Forbidden",
                                      "<p>Bad Host header.</p>"))
                return
            path = urlparse(self.path).path
            if not path.startswith("/create/"):
                self._send(404, _page("Not found",
                                      "<p>Unknown page.</p>"))
                return
            key = path[len("/create/"):]
            if key not in _FORMS:
                self._send(404, _page("Not found",
                                      "<p>Unknown form.</p>"))
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > 65536:
                self._send(413, _page("Too large",
                                      "<p>Form body too large.</p>"))
                return
            raw = self.rfile.read(length).decode("utf-8", "replace")
            form = parse_qs(raw)
            supplied = form.get("_token", [""])[0]
            if not hmac.compare_digest(supplied, token):
                self._send(403, _page(
                    "Forbidden",
                    "<p>Bad form token; reload the setup page.</p>"))
                return
            try:
                values = _form_values(form, _FORMS[key][1])
                result = _submit(service, key, values)
            except DojoError as exc:
                self._send(400, _page(
                    "Could not save",
                    f"<p>{_esc(exc)}</p>"
                    "<p><a href=\"/setup\">Back to setup</a></p>"))
                return
            except Exception as exc:  # never leak a stack trace
                self._send(500, _page(
                    "Error", f"<p>{_esc(type(exc).__name__)}</p>"))
                return
            body = ("<p>Saved.</p><pre>"
                    + _esc(json.dumps(result, indent=2, default=str))
                    + "</pre><p><a href=\"/setup\">Back to setup</a>"
                    " · <a href=\"/\">Dashboard</a></p>")
            self._send(200, _page(_FORMS[key][0], body))

    return Handler


def serve(service, port=8765):
    """Serve on 127.0.0.1 only (never a public interface)."""
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 1 <= port <= 65535:
        raise ValidationError("port must be between 1 and 65535")
    server = ThreadingHTTPServer(("127.0.0.1", port),
                                 make_handler(service))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
