"""Local web dashboard for WeddingDesk Pro.

Read-only, localhost only, no external assets. Host header is
validated against DNS rebinding; all output is HTML-escaped.
"""
from __future__ import annotations

import html
import socket
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import domain as d
from .errors import ValidationError, WeddingError
from .reports import Reports, _couple

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _money(cents, currency):
    return _esc(d.format_money(cents or 0, currency))


def _page(title, body):
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - WeddingDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:64rem;
padding:0 1rem;color:#222;background:#fff}}
nav a{{margin-right:1rem}} table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #ccc;padding:.4rem .6rem;text-align:left}}
.cards{{display:flex;flex-wrap:wrap;gap:1rem}}
.card{{border:1px solid #ccc;border-radius:.5rem;padding:1rem;min-width:10rem}}
.card b{{font-size:1.4rem;display:block}} .warn{{color:#b00}}
</style></head><body>
<nav><a href="/">Dashboard</a><a href="/weddings">Weddings</a>
<a href="/vendors">Vendors</a><a href="/reports">Reports</a></nav>
<h1>{_esc(title)}</h1>{body}
<footer><p>WeddingDesk Pro - local-first, your data stays on this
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
    cards = "".join(
        f'<div class="card"><b>{_esc(value)}</b>{_esc(label)}</div>'
        for label, value in (
            ("Weddings", summary["weddings_total"]),
            ("Upcoming (90 days)", summary["upcoming_90d"]),
            ("Overdue tasks", summary["overdue_tasks"]),
            ("Overdue client payments",
             summary["overdue_client_payments"]),
            ("Overdue vendor payments",
             summary["overdue_vendor_payments"]),
            ("Net collected", d.format_money(
                summary["net_collected_cents"], currency)),
            ("Client outstanding", d.format_money(
                summary["client_outstanding_cents"], currency)),
            ("Vendor due", d.format_money(summary["vendor_due_cents"],
                                          currency)),
        ))
    upcoming = _table(
        ["Date", "Couple", "Venue", "Status", "Days"],
        [[_esc(w["wedding_date"]), _esc(_couple(w)),
          _esc(w["venue_name"]), _esc(w["status"]),
          _esc(w["days_until"])] for w in reports.upcoming(90)])
    overdue = reports.overdue()
    task_rows = [[_esc(t["due_on"]), _esc(t["title"]), _esc(t["owner"]),
                  _esc(t["days_overdue"])] for t in overdue["tasks"]]
    pay_rows = [[_esc(p["kind"]), _esc(p["label"]), _esc(p["due_on"]),
                 _money(p["amount_cents"], currency),
                 _esc(p["days_overdue"])]
                for p in overdue["client_payments"]
                + overdue["vendor_payments"]]
    warnings = "".join(
        f'<p class="warn">{_esc(w["vendor"])}: {_esc(w["kind"])} '
        f'{_esc(w["level"])} ({_esc(w["expires_on"])})</p>'
        for w in summary["vendor_warnings"])
    warnings += "".join(
        f'<p class="warn">{_esc(w["couple"])}: '
        f'{_esc(w["confirmed_heads"])} confirmed heads exceed '
        f'venue capacity {_esc(w["venue_capacity"])}</p>'
        for w in summary.get("capacity_warnings", []))
    if summary.get("mixed_currencies"):
        others = ", ".join(
            f'{code} net '
            f'{d.format_money(entry["net_collected_cents"], code)}'
            for code, entry in sorted(
                summary["by_currency"].items())
            if code != currency)
        warnings += (f'<p class="warn">Money cards show '
                     f'{_esc(currency)} only; other currencies: '
                     f'{_esc(others)}</p>')
    body = (f'<div class="cards">{cards}</div>{warnings}'
            f"<h2>Upcoming weddings</h2>{upcoming}"
            f"<h2>Overdue tasks</h2>"
            + _table(["Due", "Task", "Owner", "Days overdue"], task_rows)
            + "<h2>Overdue payments</h2>"
            + _table(["Kind", "Label", "Due", "Amount", "Days overdue"],
                     pay_rows))
    return _page(summary["business_name"], body)


def render_weddings(service):
    rows = []
    for wedding in service.list_weddings():
        rsvp = service.rsvp_summary(wedding["id"])
        rows.append([_esc(wedding["id"]), _esc(_couple(wedding)),
                     _esc(wedding["wedding_date"]),
                     _esc(wedding["status"]),
                     _esc(wedding["package_tier"]),
                     _esc(rsvp["confirmed_heads"]),
                     _esc(rsvp["invited_parties"])])
    return _page("Weddings", _table(
        ["ID", "Couple", "Date", "Status", "Package",
         "Confirmed heads", "Invited parties"], rows))


def render_vendors(service):
    rows = [[_esc(v["id"]), _esc(v["name"]), _esc(v["category"]),
             _esc(v["rating"]), _esc(v["insurance_expires_on"]),
             _esc(v["license_expires_on"])]
            for v in service.list_vendors()]
    return _page("Vendors", _table(
        ["ID", "Name", "Category", "Rating", "Insurance expires",
         "License expires"], rows))


def render_reports(service):
    reports = Reports(service)
    currency = service.settings()["currency"]
    conversion = reports.lead_conversion()
    months = _table(
        ["Month", "Currency", "Collected", "Refunded", "Net"],
        [[_esc(m["month"]), _esc(m.get("currency", currency)),
          _money(m["collected_cents"], m.get("currency", currency)),
          _money(m["refunded_cents"], m.get("currency", currency)),
          _money(m["net_cents"], m.get("currency", currency))]
         for m in reports.revenue_by_month()])
    packages = _table(
        ["Package", "Currency", "Weddings", "Booked value",
         "Collected"],
        [[_esc(p["package_tier"]),
          _esc(p.get("currency", currency)), _esc(p["weddings"]),
          _money(p["booked_value_cents"],
                 p.get("currency", currency)),
          _money(p["collected_cents"], p.get("currency", currency))]
         for p in reports.revenue_by_package()])
    percent = conversion["conversion_percent"]
    percent_text = "n/a" if percent is None else f"{percent}%"
    body = (f"<p>Lead conversion: {_esc(conversion['booked'])} of "
            f"{_esc(conversion['leads'])} "
            f"({_esc(percent_text)})</p>"
            f"<h2>Revenue by month</h2>{months}"
            f"<h2>Revenue by package</h2>{packages}")
    return _page("Reports", body)


def _host_is_local(host_header):
    if not host_header:
        return False
    host = host_header.strip()
    if host.lower() in LOCAL_HOSTS:
        return True
    if host.startswith("["):
        host = host[1:].split("]")[0]
    else:
        host = host.split(":")[0]
    return host.lower() in LOCAL_HOSTS


def make_handler(service):

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body):
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type",
                             "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            if not _host_is_local(self.headers.get("Host", "")):
                self._send(403, _page("Forbidden",
                                      "<p>Local access only.</p>"))
                return
            path = urlparse(self.path).path
            try:
                if path == "/":
                    body = render_dashboard(service)
                elif path == "/weddings":
                    body = render_weddings(service)
                elif path == "/vendors":
                    body = render_vendors(service)
                elif path == "/reports":
                    body = render_reports(service)
                else:
                    self._send(404, _page("Not found",
                                          "<p>Unknown page.</p>"))
                    return
            except WeddingError as exc:
                self._send(400, _page("Error",
                                      f"<p>{_esc(exc)}</p>"))
                return
            self._send(200, body)

        def do_POST(self):
            # Dashboard is read-only; mutations go through the CLI.
            self._send(405, _page(
                "Read-only",
                "<p>The dashboard is read-only; use the CLI to "
                "change data.</p>"))

    return Handler


class _ThreadingHTTPServerV6(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def make_server(service, host="127.0.0.1", port=8768):
    if host not in LOCAL_HOSTS:
        raise ValidationError(
            "dashboard binds to localhost only", "HOST")
    server_class = (_ThreadingHTTPServerV6 if host == "::1"
                    else ThreadingHTTPServer)
    return server_class((host, port), make_handler(service))


def serve(service, host="127.0.0.1", port=8768, open_browser=False):
    server = make_server(service, host, port)
    shown_host = f"[{host}]" if ":" in host else host
    url = f"http://{shown_host}:{server.server_address[1]}/"
    print(f"WeddingDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return url
