"""Localhost-only web dashboard (stdlib http.server).

Binds 127.0.0.1 only - any other host is refused. Read-only views
plus JSON endpoints; all writes go through the CLI/service layer.
"""
from __future__ import annotations

import html
import json
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import domain as d
from .errors import FrameDeskError, ValidationError
from .reports import Reports

ALLOWED_HOSTS = ("127.0.0.1", "localhost", "::1")


def _esc(value):
    return html.escape("" if value is None else str(value))


def render_dashboard(service):
    reports = Reports(service)
    summary = reports.summary()
    jobs = service.list_jobs()
    active = [j for j in jobs if j["status"] in d.ACTIVE_JOB_STATUSES]
    low = service.low_stock()
    unclaimed = service.unclaimed_jobs()
    currency = summary["currency"]

    def money(cents, cur=None):
        return _esc(d.format_money(cents, cur or currency))

    job_rows = "".join(
        f"<tr><td>{_esc(j['ticket_number'])}</td>"
        f"<td>{_esc(j['kind'])}</td><td>{_esc(j['status'])}</td>"
        f"<td>{money(j['total_cents'], j['currency'])}</td>"
        f"<td>{_esc(j['promised_on'] or '-')}</td></tr>"
        for j in active[:50]) or \
        "<tr><td colspan='5'>No active jobs</td></tr>"
    low_rows = "".join(
        f"<tr><td>{_esc(i['sku'])}</td><td>{_esc(i['name'])}</td>"
        f"<td>{i['quantity']} {_esc(i['unit'])}</td>"
        f"<td>{i['reorder_level']}</td></tr>"
        for i in low[:50]) or \
        "<tr><td colspan='4'>Stock levels are healthy</td></tr>"
    receivable = ", ".join(
        money(v, k) for k, v in
        summary["receivable_by_currency"].items()) or "none"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>{_esc(summary['shop_name'])} — FrameDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem;background:#f5f1ea;
color:#2a241c}} h1{{font-size:1.5rem}} .cards{{display:flex;gap:1rem;
flex-wrap:wrap}} .card{{background:#fff;border:1px solid #ddd2bd;
border-radius:8px;padding:1rem 1.25rem;min-width:10rem}}
.card b{{display:block;font-size:1.4rem}} table{{border-collapse:collapse;
background:#fff;margin:1rem 0}} th,td{{border:1px solid #ddd2bd;
padding:.4rem .7rem;text-align:left}} th{{background:#efe7d6}}
</style></head><body>
<h1>{_esc(summary['shop_name'])}</h1>
<p>Picture framing studio — local dashboard</p>
<div class="cards">
<div class="card"><b>{summary['jobs_active']}</b>active jobs</div>
<div class="card"><b>{summary['artworks_in_studio']}</b>artworks in studio</div>
<div class="card"><b>{summary['customers']}</b>customers</div>
<div class="card"><b>{summary['unclaimed_jobs']}</b>unclaimed</div>
<div class="card"><b>{summary['open_claims']}</b>open claims</div>
<div class="card"><b>{receivable}</b>receivable</div>
</div>
<h2>Active framing jobs</h2>
<table><tr><th>Ticket</th><th>Kind</th><th>Status</th><th>Total</th>
<th>Promised</th></tr>{job_rows}</table>
<h2>Low stock materials</h2>
<table><tr><th>SKU</th><th>Material</th><th>On hand</th>
<th>Reorder at</th></tr>{low_rows}</table>
<p>{len(unclaimed)} job(s) awaiting collection.</p>
</body></html>"""


def make_handler(service):
    reports = Reports(service)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, content_type):
            payload = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, code, payload):
            self._send(code, json.dumps(payload, default=str),
                       "application/json")

        def _host_allowed(self):
            # DNS-rebinding defence: only a literal localhost
            # Host, optionally with one valid port, is served.
            # Prefix tricks like "[::1]evil" or "127.0.0.1:abc"
            # are refused, not parsed leniently.
            host = (self.headers.get("Host") or "").strip().lower()
            match = re.fullmatch(
                r"(127\.0\.0\.1|localhost|\[::1\])"
                r"(?::([0-9]{1,5}))?", host)
            if not match:
                return False
            if match.group(2) is not None and \
                    not (1 <= int(match.group(2)) <= 65535):
                return False
            return True

        def do_GET(self):
            if not self._host_allowed():
                self._json(403, {"error": "forbidden host"})
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = {k: v[0] for k, v in
                     parse_qs(parsed.query).items()}
            try:
                if path == "/":
                    self._send(200, render_dashboard(service),
                               "text/html; charset=utf-8")
                elif path == "/api/summary":
                    self._json(200, reports.summary())
                elif path == "/api/jobs":
                    self._json(200, service.list_jobs(
                        status=query.get("status", ""),
                        kind=query.get("kind", "")))
                elif path == "/api/artworks":
                    self._json(200, service.list_artworks(
                        status=query.get("status", "")))
                elif path == "/api/customers":
                    self._json(200, service.list_customers(
                        search=query.get("search", "")))
                elif path == "/api/inventory":
                    self._json(200, service.list_inventory(
                        low_only=query.get("low") == "1"))
                elif path == "/api/unclaimed":
                    self._json(200, service.unclaimed_jobs())
                elif path == "/api/report":
                    name = query.pop("name", "summary")
                    self._json(200, reports.report(name, **query))
                elif path == "/health":
                    self._json(200, {"status": "ok",
                                     "app": "framedesk-pro"})
                else:
                    self._json(404, {"error": "not found"})
            except FrameDeskError as exc:
                self._json(400, {"error": str(exc),
                                 "code": exc.code})
            except Exception:  # never leak exception details
                self._json(500, {"error": "internal error"})

        def _method_not_allowed(self, head=False):
            if not self._host_allowed():
                self._json(403, {"error": "forbidden host"})
                return
            body = json.dumps(
                {"error": "dashboard is read-only; "
                          "use the CLI for changes"}).encode()
            self.send_response(405)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Allow", "GET")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def do_POST(self):
            self._method_not_allowed()

        def do_PUT(self):
            self._method_not_allowed()

        def do_DELETE(self):
            self._method_not_allowed()

        def do_PATCH(self):
            self._method_not_allowed()

        def do_OPTIONS(self):
            self._method_not_allowed()

        def do_HEAD(self):
            self._method_not_allowed(head=True)

        def do_TRACE(self):
            self._method_not_allowed()

        def do_CONNECT(self):
            self._method_not_allowed()

    return Handler


def serve(service, host="127.0.0.1", port=8765):
    if host not in ALLOWED_HOSTS:
        raise ValidationError(
            "the dashboard binds localhost only "
            f"({', '.join(ALLOWED_HOSTS)}); refusing {host!r}")
    if isinstance(port, bool) or not isinstance(port, int) \
            or not (0 <= port <= 65535):
        raise ValidationError("port must be an integer 0-65535")
    if host == "::1":
        class ServerV6(ThreadingHTTPServer):
            address_family = socket.AF_INET6
        return ServerV6((host, port), make_handler(service))
    return ThreadingHTTPServer((host, port), make_handler(service))
