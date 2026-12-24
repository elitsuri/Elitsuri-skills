"""Read-only localhost dashboard for BikeDesk Pro.

Binds 127.0.0.1 only (a non-localhost bind is refused), rejects
foreign or duplicate Host headers, and serves GET only: every write
goes through the CLI or the service API.
"""
from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .domain import format_money
from .errors import ValidationError
from .reports import Reports

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def _esc(value):
    return html.escape(str(value), quote=True)


def render_dashboard(service):
    reports = Reports(service)
    summary = reports.summary()
    wip = reports.wip_report()
    currency = summary["currency"]

    def money(cents, cur=None):
        return _esc(format_money(cents, cur or currency))

    balances = "".join(
        f"<li>{money(amount, cur)}</li>"
        for cur, amount in sorted(
            summary["job_balances_by_currency"].items())) or "<li>none</li>"
    rows = "".join(
        "<tr>"
        f"<td>{_esc(r['ticket_number'])}</td><td>{_esc(r['kind'])}</td>"
        f"<td>{_esc(r['status'])}</td><td>{r['age_days']}d</td>"
        f"<td>{money(r['balance_cents'], r['currency'])}</td>"
        f"<td>{'OVERDUE' if r['overdue'] else ''}</td></tr>"
        for r in wip) or '<tr><td colspan="6">No open jobs</td></tr>'
    statuses = "".join(
        f"<li>{_esc(k)}: {v}</li>"
        for k, v in summary["jobs_by_status"].items()) or "<li>none</li>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>{_esc(summary['shop_name'])} - BikeDesk Pro</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;color:#1c2733}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccd;padding:.4rem .7rem}}
.cards{{display:flex;gap:1rem;flex-wrap:wrap}}
.card{{border:1px solid #ccd;border-radius:.6rem;padding:1rem;min-width:9rem}}
.card b{{font-size:1.6rem;display:block}}</style></head>
<body><h1>{_esc(summary['shop_name'])}</h1>
<p>BikeDesk Pro dashboard (read-only, localhost).</p>
<div class="cards">
<div class="card"><b>{summary['customers']}</b>customers</div>
<div class="card"><b>{summary['bikes']}</b>bikes</div>
<div class="card"><b>{summary['jobs_open']}</b>open jobs</div>
<div class="card"><b>{summary['low_stock']}</b>low-stock parts</div>
<div class="card"><b>{summary['due_reminders']}</b>due reminders</div>
</div>
<h2>Job balances by currency</h2><ul>{balances}</ul>
<h2>Jobs by status</h2><ul>{statuses}</ul>
<h2>Work in progress</h2>
<table><tr><th>Ticket</th><th>Kind</th><th>Status</th><th>Age</th>
<th>Balance</th><th></th></tr>{rows}</table>
</body></html>"""


def make_handler(service):
    reports = Reports(service)

    class Handler(BaseHTTPRequestHandler):
        server_version = "BikeDeskPro/1.0"

        def log_message(self, *args):
            pass

        def _host_ok(self):
            hosts = self.headers.get_all("Host") or []
            if len(hosts) != 1:
                return False
            host = hosts[0].strip().lower()
            if host.startswith("["):
                name = host[1:].split("]")[0]
            else:
                name = host.split(":")[0]
            return name in LOCAL_HOSTS

        def _send(self, status, body, content_type):
            payload = body.encode() if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; "
                "base-uri 'none'; frame-ancestors 'none'")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        def do_GET(self):
            if not self._host_ok():
                self._send(400, "bad host", "text/plain; charset=utf-8")
                return
            path = urlparse(self.path).path
            try:
                if path == "/":
                    self._send(200, render_dashboard(service),
                               "text/html; charset=utf-8")
                elif path == "/health":
                    self._send(200, json.dumps(
                        {"app": "bikedesk-pro", "status": "ok"}),
                        "application/json")
                elif path == "/api/summary":
                    self._send(200, json.dumps(reports.summary()),
                               "application/json")
                elif path == "/api/jobs":
                    self._send(200, json.dumps(reports.jobs_report()),
                               "application/json")
                elif path == "/api/wip":
                    self._send(200, json.dumps(reports.wip_report()),
                               "application/json")
                else:
                    self._send(404, "not found",
                               "text/plain; charset=utf-8")
            except Exception as error:  # never leak a stack trace
                self._send(500, json.dumps({"error": str(error)}),
                           "application/json")

        def _method_not_allowed(self):
            self._send(405, "read-only dashboard",
                       "text/plain; charset=utf-8")

        do_HEAD = _method_not_allowed
        do_OPTIONS = _method_not_allowed
        do_POST = _method_not_allowed
        do_PUT = _method_not_allowed
        do_DELETE = _method_not_allowed
        do_PATCH = _method_not_allowed

    return Handler


def serve(service, host="127.0.0.1", port=8765):
    if host not in LOCAL_HOSTS:
        raise ValidationError(
            "dashboard binds localhost only; refusing non-localhost "
            f"host {host!r}")
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 0 <= port <= 65535:
        raise ValidationError("port must be an integer 0-65535")
    server = ThreadingHTTPServer((host, port), make_handler(service))
    return server
