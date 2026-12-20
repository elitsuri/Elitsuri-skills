"""Read-only localhost dashboard for YogaDesk Pro.

No forms, no POST, no external assets. Every database value is
HTML-escaped. Binds to 127.0.0.1 by default; binding elsewhere warns
loudly because there is no login.
"""
from __future__ import annotations

import html
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .domain import format_cents
from .reports import Reports

_CSS = """
body{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:2rem;
background:#f7f5f0;color:#263238}
h1{color:#33691e} h2{color:#558b2f;margin-top:2rem}
table{border-collapse:collapse;background:#fff;min-width:60%}
th,td{border:1px solid #d7ccc8;padding:.4rem .7rem;text-align:left}
th{background:#e8f5e9}
.cards{display:flex;gap:1rem;flex-wrap:wrap}
.card{background:#fff;border:1px solid #d7ccc8;border-radius:.6rem;
padding:1rem 1.4rem;min-width:9rem}
.card b{display:block;font-size:1.6rem;color:#33691e}
nav a{margin-right:1rem;color:#33691e}
"""


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>"
        for row in rows)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}">Nothing here yet.</td></tr>'
    return f"<table><tr>{head}</tr>{body}</table>"


def _page(title, body):
    return ("<!DOCTYPE html><html lang=\"en\"><head><meta charset="
            f"\"utf-8\"><title>{_esc(title)}</title><style>{_CSS}</style>"
            "</head><body>"
            "<nav><a href=\"/\">Overview</a>"
            "<a href=\"/schedule\">Schedule</a>"
            "<a href=\"/members\">Members</a>"
            "<a href=\"/reports\">Reports</a></nav>"
            f"{body}</body></html>")


def render_overview(service):
    reports = Reports(service)
    summary = reports.summary()
    currency = service.get_settings()["currency"]
    cards = [
        ("Active members", summary["members_active"]),
        ("Active memberships", summary["memberships_active"]),
        ("Credits outstanding", summary["credits_outstanding"]),
        ("Upcoming classes", summary["sessions_scheduled"]),
        ("Waitlist", summary["waitlist_waiting"]),
        ("Outstanding", format_cents(summary["outstanding_cents"],
                                     currency)),
        ("Deposits held", format_cents(summary["deposits_held_cents"],
                                       currency)),
    ]
    card_html = "".join(
        f'<div class="card"><b>{_esc(v)}</b>{_esc(k)}</div>'
        for k, v in cards)
    now = service._now().isoformat(timespec="seconds")
    sessions = [s for s in service.list_sessions(status="scheduled")
                if s["starts_at"] >= now][:20]
    rows = [[s["starts_at"], s["title"] or s["class_type"],
             s["class_type"], s["level"],
             f"{s['booked_count']}/{s['capacity']}"]
            for s in sessions]
    body = (f"<h1>{_esc(summary['studio_name'])}</h1>"
            f'<div class="cards">{card_html}</div>'
            "<h2>Upcoming classes</h2>" +
            _table(["Starts", "Title", "Type", "Level", "Booked"],
                   rows))
    return _page(summary["studio_name"], body)


def render_schedule(service):
    sessions = service.list_sessions()
    instructors = {i["id"]: i["name"]
                   for i in service.list_instructors()}
    rooms = {r["id"]: r["name"] for r in service.list_rooms()}
    rows = [[s["starts_at"], s["ends_at"],
             s["title"] or s["class_type"], s["class_type"], s["level"],
             instructors.get(s["instructor_id"], ""),
             rooms.get(s["room_id"], ""),
             f"{s['booked_count']}/{s['capacity']}", s["status"]]
            for s in sessions]
    body = "<h1>Schedule</h1>" + _table(
        ["Starts", "Ends", "Title", "Type", "Level", "Instructor",
         "Room", "Booked", "Status"], rows)
    return _page("Schedule", body)


def render_members(service):
    rows = []
    for member in service.list_members():
        balance = service.member_balance(member["id"])
        rows.append([member["name"], member["level"], member["status"],
                     member["email"], member["phone"],
                     "yes" if member["waiver_signed"] else "NO",
                     member["waiver_expires"] or "-",
                     "flag" if member["health_flag"] else "-",
                     format_cents(balance["balance_cents"])])
    body = "<h1>Members</h1>" + _table(
        ["Name", "Level", "Status", "Email", "Phone", "Waiver",
         "Waiver expires", "Health", "Balance"], rows)
    return _page("Members", body)


def render_reports(service):
    reports = Reports(service)
    currency = service.get_settings()["currency"]
    revenue = reports.revenue()
    utilization = reports.utilization()
    attendance = reports.attendance()
    payroll = reports.instructor_payroll()
    health = reports.membership_health()
    body = (
        "<h1>Reports</h1>"
        f"<p>Collected revenue: <b>{_esc(format_cents(revenue['total_cents'], currency))}</b></p>"
        f"<p>Class utilization: <b>{utilization['utilization_percent_x100'] / 100:.2f}%</b> "
        f"({utilization['booked']}/{utilization['capacity']} places)</p>"
        f"<p>Attendance: <b>{attendance['attendance_percent_x100'] / 100:.2f}%</b>, "
        f"no-shows: <b>{attendance['no_show_percent_x100'] / 100:.2f}%</b></p>"
        f"<p>Instructor payroll (completed): <b>{_esc(format_cents(payroll['total_pay_cents'], currency))}</b></p>"
        f"<p>Credit liability: <b>{_esc(format_cents(health['credit_liability_cents'], currency))}</b></p>"
        "<h2>Revenue by kind</h2>" +
        _table(["Kind", "Collected"],
               [[k, format_cents(v, currency)]
                for k, v in sorted(revenue["by_kind"].items())]) +
        "<h2>Payroll by instructor</h2>" +
        _table(["Instructor", "Classes", "Pay"],
               [[r["instructor_name"], r["classes"],
                 format_cents(r["pay_cents"], currency)]
                for r in payroll["by_instructor"]]))
    return _page("Reports", body)


_ROUTES = {"/": render_overview, "/schedule": render_schedule,
           "/members": render_members, "/reports": render_reports}


def make_handler(service_factory):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlparse(self.path).path
            service = service_factory()
            try:
                if path == "/api/summary":
                    payload = json.dumps(
                        Reports(service).summary()).encode()
                    self._send(200, payload, "application/json")
                elif path in _ROUTES:
                    self._send(200, _ROUTES[path](service).encode(),
                               "text/html; charset=utf-8")
                else:
                    self._send(404, b"Not found", "text/plain")
            finally:
                close = getattr(service, "close", None)
                if close and getattr(service, "_owned", False):
                    close()

        def do_POST(self):
            self._send(405, b"Read-only dashboard", "text/plain")

        def _send(self, status, payload, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            # Pages list member emails/phones/health flags: never
            # cache them, and lock the page down with a CSP.
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; "
                "base-uri 'none'; frame-ancestors 'none'")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    return Handler


def serve(db_path="yogadesk.db", host="127.0.0.1", port=8765):
    from .services import YogaService

    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"WARNING: binding to {host} exposes a dashboard with "
              "no login to your network.", file=sys.stderr)

    def factory():
        # Fresh connection per request: no shared-connection races.
        service = YogaService(db_path)
        service._owned = True
        return service

    server = ThreadingHTTPServer((host, port), make_handler(factory))
    print(f"YogaDesk dashboard at http://{host}:{port}/ (Ctrl+C stops)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
