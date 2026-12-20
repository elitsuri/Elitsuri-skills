"""Local web dashboard for PhotoDesk Pro.

Read-only, localhost only, no external assets. Host header is
validated against DNS rebinding; all output is HTML-escaped.
"""
from __future__ import annotations

import html
import re
import socket
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import domain as d
from .errors import PhotoError, ValidationError
from .reports import Reports

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _money(cents, currency):
    return _esc(d.format_money(cents or 0, currency))


def _page(title, body):
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - PhotoDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:64rem;
padding:0 1rem;color:#222;background:#fff}}
nav a{{margin-right:1rem}} table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #ccc;padding:.4rem .6rem;text-align:left}}
.cards{{display:flex;flex-wrap:wrap;gap:1rem}}
.card{{border:1px solid #ccc;border-radius:.5rem;padding:1rem;min-width:10rem}}
.card b{{font-size:1.4rem;display:block}} .warn{{color:#b00}}
</style></head><body>
<nav><a href="/">Dashboard</a><a href="/bookings">Bookings</a>
<a href="/clients">Clients</a><a href="/pipeline">Pipeline</a>
<a href="/reports">Reports</a></nav>
<h1>{_esc(title)}</h1>{body}
<footer><p>PhotoDesk Pro - local-first, your data stays on this
computer.</p></footer></body></html>"""


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row)
                   + "</tr>" for row in rows)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}">Nothing here yet.</td></tr>'
    return f"<table><tr>{head}</tr>{body}</table>"


def render_dashboard(service):
    reports = Reports(service)
    summary = reports.summary()
    currency = summary["currency"]
    booked = sum(count for status, count
                 in summary["bookings_by_status"].items()
                 if status not in ("inquiry", "cancelled", "no-show"))
    cards = "".join(
        f'<div class="card"><b>{_esc(value)}</b>{_esc(label)}</div>'
        for label, value in (
            ("Clients", summary["clients_total"]),
            ("Photographers", summary["photographers_total"]),
            ("Active bookings", booked),
            ("Upcoming (90 days)", summary["upcoming_90d"]),
            ("Pipeline overdue", summary["pipeline_overdue"]),
            ("Overdue payments", summary["overdue_payments"]),
            ("Net collected", d.format_money(
                summary["net_collected_cents"], currency)),
            ("Outstanding", d.format_money(
                summary["outstanding_cents"], currency)),
            ("Waitlist waiting", summary["waitlist_waiting"]),
        ))
    upcoming = _table(
        ["Date", "Time", "Client", "Photographer", "Package", "Status",
         "Days"],
        [[_esc(b["shoot_date"]), _esc(b["start_time"]),
          _esc(b["client_name"]), _esc(b["photographer_name"] or ""),
          _esc(b["package_name"] or ""), _esc(b["status"]),
          _esc(b["days_until"])] for b in reports.upcoming(90)])
    overdue = reports.overdue()
    pipeline_rows = [[_esc(b["stage_due_date"]), _esc(b["client_name"]),
                      _esc(b["status"]), _esc(b["days_overdue"])]
                     for b in overdue["pipeline"]]
    pay_rows = [[_esc(p["client_name"] or ""), _esc(p["kind"]),
                 _esc(p["due_date"]),
                 _money(p["amount_cents"], p["currency"]),
                 _esc(p["days_overdue"])] for p in overdue["payments"]]
    warnings = "".join(
        f'<p class="warn">{_esc(w["photographer"])}: {_esc(w["kind"])} '
        f'{_esc(w["level"])} ({_esc(w["expires_on"])})</p>'
        for w in summary["photographer_warnings"])
    for alert in reports.gear_alerts()["alerts"]:
        warnings += (f'<p class="warn">Gear {_esc(alert["gear"])}: '
                     f'{_esc(alert["status"])}'
                     + (f' until {_esc(alert["maintenance_until"])}'
                        if alert["maintenance_until"] else "")
                     + "</p>")
    leads = reports.lead_pipeline()
    if leads["followups_due"]:
        warnings += (f'<p class="warn">{len(leads["followups_due"])} '
                     "lead follow-up(s) due.</p>")
    if summary.get("mixed_currencies"):
        others = ", ".join(
            f'{code} net '
            f'{d.format_money(entry["net_cents"], code)}'
            for code, entry in sorted(summary["by_currency"].items())
            if code != currency)
        warnings += (f'<p class="warn">Money cards show '
                     f'{_esc(currency)} only; other currencies: '
                     f'{_esc(others)}</p>')
    body = (f'<div class="cards">{cards}</div>{warnings}'
            f"<h2>Upcoming shoots</h2>{upcoming}"
            "<h2>Overdue delivery pipeline</h2>"
            + _table(["Stage due", "Client", "Stage", "Days overdue"],
                     pipeline_rows)
            + "<h2>Overdue payments</h2>"
            + _table(["Client", "Kind", "Due", "Amount", "Days overdue"],
                     pay_rows))
    return _page(summary["business_name"], body)


def render_bookings(service):
    clients = {c["id"]: c["name"]
               for c in service.list_clients(include_inactive=True)}
    people = {p["id"]: p["name"]
              for p in service.list_photographers(include_inactive=True)}
    rows = []
    for booking in service.list_bookings():
        balance = service.booking_balance(booking["id"])
        rows.append([_esc(booking["id"]), _esc(booking["shoot_date"]),
                     _esc(d.format_time_of_day(booking["start_min"])),
                     _esc(clients.get(booking["client_id"], "")),
                     _esc(people.get(booking["photographer_id"], "")),
                     _esc(booking["status"]),
                     _money(balance["total_cents"], booking["currency"]),
                     _money(balance["balance_cents"],
                            booking["currency"])])
    return _page("Bookings", _table(
        ["ID", "Date", "Time", "Client", "Photographer", "Status",
         "Total", "Balance"], rows))


def render_clients(service):
    rows = [[_esc(c["id"]), _esc(c["name"]), _esc(c["client_type"]),
             _esc(c["source"]), _esc(c["lead_status"]),
             _esc(c["next_followup_date"]), _esc(c["email"]),
             _esc(c["phone"])] for c in service.list_clients()]
    return _page("Clients", _table(
        ["ID", "Name", "Type", "Source", "Lead stage", "Follow-up",
         "Email", "Phone"], rows))


def render_pipeline(service):
    reports = Reports(service)
    rows = [[_esc(b["id"]), _esc(b["client_name"]),
             _esc(b["photographer_name"] or ""), _esc(b["shoot_date"]),
             _esc(b["status"]), _esc(b["stage_due_date"]),
             _esc("OVERDUE" if b["overdue"] else ""),
             _esc(b["proof_selected"]), _esc(b["proof_total"])]
            for b in reports.pipeline()]
    return _page("Delivery pipeline", _table(
        ["ID", "Client", "Photographer", "Shoot date", "Stage",
         "Stage due", "Flag", "Proofs selected", "Proofs total"], rows))


def render_reports(service):
    reports = Reports(service)
    currency = service.settings()["currency"]
    conversion = reports.conversion()
    months = _table(
        ["Month", "Currency", "Collected", "Refunded", "Net"],
        [[_esc(m["month"]), _esc(m["currency"]),
          _money(m["collected_cents"], m["currency"]),
          _money(m["refunded_cents"], m["currency"]),
          _money(m["net_cents"], m["currency"])]
         for m in reports.revenue_by_month()])
    packages = _table(
        ["Package", "Currency", "Bookings", "Booked value", "Collected"],
        [[_esc(p["package"]), _esc(p["currency"]), _esc(p["bookings"]),
          _money(p["booked_value_cents"], p["currency"]),
          _money(p["collected_cents"], p["currency"])]
         for p in reports.revenue_by_package()])
    profit = _table(
        ["Currency", "Net collected", "Expenses", "Profit"],
        [[_esc(p["currency"]),
          _money(p["net_collected_cents"], p["currency"]),
          _money(p["expenses_cents"], p["currency"]),
          _money(p["profit_cents"], p["currency"])]
         for p in reports.profit()])
    rate = conversion["conversion_rate"]
    rate_text = "n/a" if rate is None else f"{rate:.0%}"
    sla = reports.turnaround_sla()
    sla_rate = sla["compliance_rate"]
    sla_text = "n/a" if sla_rate is None else f"{sla_rate:.0%}"
    body = (f"<p>Inquiry conversion: {_esc(conversion['converted'])} of "
            f"{_esc(conversion['bookings_total'])} ({_esc(rate_text)}). "
            f"Delivery on time: {_esc(sla['on_time'])} of "
            f"{_esc(sla['delivered'])} ({_esc(sla_text)}). "
            f"Studio currency: {_esc(currency)}.</p>"
            f"<h2>Revenue by month</h2>{months}"
            f"<h2>Revenue by package</h2>{packages}"
            f"<h2>Profit</h2>{profit}")
    return _page("Reports", body)


_HOST_RE = re.compile(
    r"(?:localhost|127\.0\.0\.1)(?::([0-9]{1,5}))?", re.IGNORECASE)
_HOST_V6_RE = re.compile(r"\[::1\](?::([0-9]{1,5}))?")


def _host_is_local(host_header):
    """Strict Host check against DNS rebinding.

    Accepts exactly ``localhost``, ``127.0.0.1`` or ``[::1]`` (bare
    ``::1`` too), each with an optional ``:port`` of digits in
    1-65535. Anything else -- userinfo (``@``), a trailing dot, a
    non-numeric port, trailing junk after ``]`` -- is rejected.
    """
    if not host_header or not isinstance(host_header, str):
        return False
    host = host_header.strip()
    if host == "::1":
        return True
    match = _HOST_V6_RE.fullmatch(host) or _HOST_RE.fullmatch(host)
    if not match:
        return False
    port = match.group(1)
    return port is None or 1 <= int(port) <= 65535


def make_handler(service):

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body, head_only=False, allow=None):
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'")
            if allow:
                self.send_header("Allow", allow)
            self.end_headers()
            if not head_only:
                self.wfile.write(payload)

        def _forbidden(self, head_only=False):
            self._send(403, _page("Forbidden",
                                  "<p>Local access only.</p>"),
                       head_only=head_only)

        def _method_not_allowed(self, head_only=False):
            if not _host_is_local(self.headers.get("Host", "")):
                self._forbidden(head_only=head_only)
                return
            self._send(405, _page(
                "Read-only",
                "<p>The dashboard is read-only; use the CLI to "
                "change data.</p>"), head_only=head_only, allow="GET")

        def do_GET(self):
            if not _host_is_local(self.headers.get("Host", "")):
                self._forbidden()
                return
            path = urlparse(self.path).path
            try:
                if path == "/":
                    body = render_dashboard(service)
                elif path == "/bookings":
                    body = render_bookings(service)
                elif path == "/clients":
                    body = render_clients(service)
                elif path == "/pipeline":
                    body = render_pipeline(service)
                elif path == "/reports":
                    body = render_reports(service)
                else:
                    self._send(404, _page("Not found",
                                          "<p>Unknown page.</p>"))
                    return
            except PhotoError as exc:
                self._send(400, _page("Error", f"<p>{_esc(exc)}</p>"))
                return
            self._send(200, body)

        def do_POST(self):
            self._method_not_allowed()

        def do_HEAD(self):
            self._method_not_allowed(head_only=True)

        def do_PUT(self):
            self._method_not_allowed()

        def do_DELETE(self):
            self._method_not_allowed()

        def do_PATCH(self):
            self._method_not_allowed()

        def do_OPTIONS(self):
            self._method_not_allowed()

        def do_TRACE(self):
            self._method_not_allowed()

    return Handler


class _ThreadingHTTPServerV6(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def make_server(service, host="127.0.0.1", port=8769):
    if host not in LOCAL_HOSTS:
        raise ValidationError("dashboard binds to localhost only", "HOST")
    server_class = (_ThreadingHTTPServerV6 if host == "::1"
                    else ThreadingHTTPServer)
    return server_class((host, port), make_handler(service))


def serve(service, host="127.0.0.1", port=8769, open_browser=False):
    server = make_server(service, host, port)
    shown_host = f"[{host}]" if ":" in host else host
    url = f"http://{shown_host}:{server.server_address[1]}/"
    print(f"PhotoDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return url
