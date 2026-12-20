"""Local web dashboard for MusicDesk Pro (stdlib http.server).

Binds to localhost only (127.0.0.1, localhost or ::1) and rejects
requests whose Host header is not a localhost name, so a malicious
website cannot read the pages through DNS rebinding. Read-only:
every change goes through the CLI / Python API so the dashboard
can never double-book anything. All interpolated values are
HTML-escaped and responses carry restrictive security headers.
"""
from __future__ import annotations

import html
import json
import socket
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .domain import format_cents
from .reports import Reports

_CSS = """
body{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:0;
 background:#f6f4ef;color:#222}
header{background:#2e2a4f;color:#fff;padding:16px 24px}
header h1{margin:0;font-size:22px}
nav a{color:#cfc9ff;margin-right:16px;text-decoration:none}
main{padding:20px 24px;max-width:1100px;margin:0 auto}
.cards{display:flex;flex-wrap:wrap;gap:12px}
.card{background:#fff;border:1px solid #ddd;border-radius:10px;
 padding:14px 18px;min-width:150px}
.card .n{font-size:26px;font-weight:700}
.card .l{color:#666;font-size:13px}
table{border-collapse:collapse;background:#fff;width:100%;
 margin:12px 0}
th,td{border:1px solid #ddd;padding:7px 10px;text-align:left;
 font-size:14px}
th{background:#efece4}
h2{margin-top:28px}
.warn{color:#a33;font-weight:600}
"""


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _money(cents, currency=""):
    return _esc(format_cents(int(cents or 0), currency))


def _page(title, school_name, body):
    return (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{_esc(title)} - MusicDesk Pro</title>"
        f"<style>{_CSS}</style></head><body>"
        f"<header><h1>{_esc(school_name)}</h1><nav>"
        "<a href=\"/\">Dashboard</a>"
        "<a href=\"/lessons\">Lessons</a>"
        "<a href=\"/students\">Students</a>"
        "<a href=\"/balances\">Balances</a>"
        "<a href=\"/reports\">Reports</a>"
        "</nav></header>"
        f"<main>{body}</main></body></html>")


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = ""
    for row in rows:
        body += "<tr>" + "".join(
            f"<td>{cell}</td>" for cell in row) + "</tr>"
    if not rows:
        body = (f"<tr><td colspan=\"{len(headers)}\">"
                "Nothing here yet.</td></tr>")
    return f"<table><tr>{head}</tr>{body}</table>"


def _lesson_rows(lessons):
    rows = []
    for lesson in lessons:
        students = ", ".join(
            _esc(s["student_name"]) for s in lesson.get("students", []))
        rows.append([
            _esc(lesson["starts_at"].replace("T", " ")[:16]),
            _esc(lesson["ends_at"][11:16]),
            _esc(lesson["instrument"]), _esc(lesson["kind"]),
            _esc(lesson.get("teacher_name", "")),
            _esc(lesson.get("room_name", "")), students,
            _esc(lesson["status"])])
    return rows


def render_dashboard(service, on_date=None):
    reports = Reports(service)
    summary = reports.summary(as_of=on_date)
    currency = service.get_settings().get("currency", "")
    cards = [
        (summary["active_students"], "Active students"),
        (summary["active_teachers"], "Teachers"),
        (summary["lessons_today"], "Lessons today"),
        (_money(summary["outstanding_cents"], currency),
         "Outstanding"),
        (_money(summary["overdue_cents"], currency), "Overdue"),
        (summary["makeup_credits_available"], "Make-up credits"),
        (summary["overdue_rentals"], "Overdue rentals"),
        (summary["low_stock_products"], "Low-stock items"),
    ]
    card_html = "".join(
        f"<div class=\"card\"><div class=\"n\">{value}</div>"
        f"<div class=\"l\">{_esc(label)}</div></div>"
        for value, label in cards)
    lessons = [l for l in summary["lessons_today_detail"]
               if l["status"] in ("scheduled", "completed")]
    balances = service.outstanding_balances(as_of=on_date)[:10]
    balance_rows = [[
        _esc(b["student_name"]), str(b["open_invoices"]),
        _money(b["balance_cents"], currency),
        (f"<span class=\"warn\">"
         f"{_money(b['overdue_cents'], currency)}</span>"
         if b["overdue_cents"] else "0.00"),
        _esc(b["oldest_due_on"])] for b in balances]
    week = reports.utilization(
        start=(on_date or date.today()),
        end=(on_date or date.today()) + timedelta(days=6))
    util_rows = [[
        _esc(t["name"]), str(t["lessons"]),
        f"{t['booked_minutes'] // 60}h {t['booked_minutes'] % 60:02d}m",
        f"{t['utilization_percent_x100'] / 100:.1f}%"]
        for t in week["teachers"]]
    body = (
        f"<h2>Today - {_esc(summary['date'])}</h2>"
        f"<div class=\"cards\">{card_html}</div>"
        "<h2>Today's lessons</h2>"
        + _table(["Starts", "Ends", "Instrument", "Kind", "Teacher",
                  "Room", "Students", "Status"], _lesson_rows(lessons))
        + "<h2>Outstanding balances</h2>"
        + _table(["Student", "Open invoices", "Balance", "Overdue",
                  "Oldest due"], balance_rows)
        + "<h2>Teacher utilization (next 7 days)</h2>"
        + _table(["Teacher", "Lessons", "Booked", "Utilization"],
                 util_rows)
        + "<p>Utilization can exceed 100% when lessons are booked "
          "outside working hours.</p>")
    return _page("Dashboard", summary["school_name"], body)


def render_lessons(service, on_date=None):
    day = on_date or date.today()
    lessons = service.list_lessons(
        start=day, end=day + timedelta(days=7))
    school = service.get_settings()["school_name"]
    body = (f"<h2>Lessons {day.isoformat()} to "
            f"{(day + timedelta(days=6)).isoformat()} (7 days)</h2>"
            + _table(["Starts", "Ends", "Instrument", "Kind",
                      "Teacher", "Room", "Students", "Status"],
                     _lesson_rows(lessons)))
    return _page("Lessons", school, body)


def render_students(service):
    school = service.get_settings()["school_name"]
    currency = service.get_settings().get("currency", "")
    rows = []
    for student in service.list_students():
        balance = service.student_balance(student["id"])
        rows.append([
            _esc(student["name"]), _esc(student["instrument"]),
            _esc(student["level"]), _esc(student["status"]),
            _esc(student["guardian_name"]),
            _esc(student["guardian_phone"]),
            _money(balance["balance_cents"], currency)])
    body = "<h2>Students</h2>" + _table(
        ["Name", "Instrument", "Level", "Status", "Guardian",
         "Guardian phone", "Balance"], rows)
    return _page("Students", school, body)


def render_balances(service):
    school = service.get_settings()["school_name"]
    currency = service.get_settings().get("currency", "")
    rows = [[
        _esc(b["student_name"]), str(b["open_invoices"]),
        _money(b["balance_cents"], currency),
        _money(b["overdue_cents"], currency),
        _esc(b["oldest_due_on"])]
        for b in service.outstanding_balances()]
    overdue = [[
        str(i["id"]), _esc(i.get("student_name", "")),
        _esc(i["kind"]), _esc(i["due_on"]),
        _money(i["balance_cents"], currency),
        _esc(i["description"])]
        for i in service.overdue_invoices()]
    body = ("<h2>Outstanding balances</h2>"
            + _table(["Student", "Open invoices", "Balance",
                      "Overdue", "Oldest due"], rows)
            + "<h2>Overdue invoices</h2>"
            + _table(["Invoice", "Student", "Kind", "Due", "Balance",
                      "Description"], overdue))
    return _page("Balances", school, body)


def render_reports(service):
    reports = Reports(service)
    school = service.get_settings()["school_name"]
    currency = service.get_settings().get("currency", "")
    payroll = reports.teacher_payroll()
    payroll_rows = [[
        _esc(t["teacher_name"]), str(t["lessons_taught"]),
        f"{t['minutes_taught'] // 60}h {t['minutes_taught'] % 60:02d}m",
        str(t["late_cancellations"]),
        _money(t["amount_cents"], currency)]
        for t in payroll["teachers"]]
    revenue = reports.revenue_by_month()
    revenue_rows = [[
        _esc(m["month"]), _money(m["invoiced_cents"], currency),
        _money(m["cash_cents"], currency), str(m["payments"])]
        for m in revenue["months"]]
    util = reports.utilization()
    util_rows = [[
        _esc(t["name"]), str(t["lessons"]),
        f"{t['utilization_percent_x100'] / 100:.1f}%"]
        for t in util["teachers"]]
    room_rows = [[
        _esc(r["name"]), str(r["lessons"]),
        f"{r['utilization_percent_x100'] / 100:.1f}%"]
        for r in util["rooms"]]
    body = (
        f"<h2>Teacher payroll ({payroll['start']} to "
        f"{payroll['end']})</h2>"
        + _table(["Teacher", "Lessons taught", "Time",
                  "Late cancels", "Amount owed"], payroll_rows)
        + "<h2>Revenue by month</h2>"
        + _table(["Month", "Invoiced", "Cash received", "Payments"],
                 revenue_rows)
        + "<h2>Teacher utilization (7 days)</h2>"
        + _table(["Teacher", "Lessons", "Utilization"], util_rows)
        + "<h2>Room utilization (7 days)</h2>"
        + _table(["Room", "Lessons", "Utilization"], room_rows))
    return _page("Reports", school, body)


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console quiet
            pass

        def _send(self, body, content_type="text/html; charset=utf-8",
                  status=200):
            data = body.encode("utf-8") if isinstance(body, str) \
                else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; "
                "base-uri 'none'; form-action 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)

        def _host_allowed(self):
            host = (self.headers.get("Host") or "").strip().lower()
            if host.startswith("["):
                name = host[1:].split("]", 1)[0]
            else:
                name = host.split(":", 1)[0]
            return name in ("127.0.0.1", "localhost", "::1")

        def do_GET(self):
            if not self._host_allowed():
                self._send("<h1>403 Forbidden</h1>", status=403)
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            try:
                on_date = None
                if query.get("date"):
                    on_date = date.fromisoformat(query["date"][0])
                if path == "/":
                    self._send(render_dashboard(service, on_date))
                elif path == "/lessons":
                    self._send(render_lessons(service, on_date))
                elif path == "/students":
                    self._send(render_students(service))
                elif path == "/balances":
                    self._send(render_balances(service))
                elif path == "/reports":
                    self._send(render_reports(service))
                elif path == "/api/summary":
                    summary = Reports(service).summary(as_of=on_date)
                    summary.pop("lessons_today_detail", None)
                    self._send(json.dumps(summary, ensure_ascii=False),
                               "application/json; charset=utf-8")
                else:
                    self._send("<h1>404 Not Found</h1>", status=404)
            except ValueError:
                self._send("<h1>400 Bad Request</h1>", status=400)
            except Exception as exc:  # never leak a stack trace
                self._send(
                    f"<h1>500</h1><p>{_esc(type(exc).__name__)}</p>",
                    status=500)

        def do_POST(self):
            if not self._host_allowed():
                self._send("<h1>403 Forbidden</h1>", status=403)
                return
            self._send("<h1>405 Method Not Allowed</h1>", status=405)

    return Handler


class _ThreadingHTTPServerV6(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def serve(service, host="127.0.0.1", port=8766):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(
            "MusicDesk Pro dashboard binds to localhost only.")
    if isinstance(port, bool) or not isinstance(port, int) or \
            not 0 <= port <= 65535:
        raise ValueError(
            f"Port must be between 0 and 65535, got {port!r}.")
    server_class = (_ThreadingHTTPServerV6 if host == "::1"
                    else ThreadingHTTPServer)
    try:
        server = server_class((host, port), make_handler(service))
    except (OSError, OverflowError) as exc:
        raise ValueError(
            f"Cannot start dashboard on {host}:{port}: {exc}"
        ) from exc
    print(f"MusicDesk Pro dashboard at http://{host}:{port}/ "
          "(Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
