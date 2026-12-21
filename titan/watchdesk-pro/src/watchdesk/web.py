"""Read-only localhost dashboard for WatchDesk Pro.

Binds to 127.0.0.1 only, validates the Host header on every method
(DNS-rebinding guard), answers GET/HEAD only (405 otherwise), and
HTML-escapes every value it renders. Mutations happen only through
the CLI / service layer.
"""
from __future__ import annotations

import html
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import domain as d
from .reports import Reports

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def _esc(value):
    return html.escape("" if value is None else str(value),
                       quote=True)


def _money(cents, currency):
    return _esc(d.format_money(cents, currency))


def _page(title, body):
    return (
        "<!DOCTYPE html><html lang=\"en\"><head>"
        "<meta charset=\"utf-8\">"
        f"<title>{_esc(title)}</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:2rem;"
        "color:#1c2430}table{border-collapse:collapse}"
        "td,th{border:1px solid #c9d2dd;padding:.35rem .6rem;"
        "text-align:left}nav a{margin-right:1rem}</style>"
        "</head><body>"
        "<nav><a href=\"/\">Overview</a><a href=\"/jobs\">Jobs</a>"
        "<a href=\"/customers\">Customers</a>"
        "<a href=\"/inventory\">Inventory</a>"
        "<a href=\"/reports\">Reports</a></nav>"
        f"<h1>{_esc(title)}</h1>{body}</body></html>")


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row)
        + "</tr>" for row in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


class Dashboard:
    def __init__(self, service):
        self.svc = service
        self.reports = Reports(service)

    def render(self, path):
        """Return (status, content_type, body_bytes)."""
        if path == "/api/summary":
            payload = json.dumps(
                self.reports.summary(), indent=2).encode()
            return 200, "application/json", payload
        if path == "/":
            summary = self.reports.summary()
            rows = [
                [_esc(key.replace("_", " ")),
                 _esc(json.dumps(value)
                      if isinstance(value, (dict, list))
                      else value)]
                for key, value in summary.items()]
            body = _page(
                summary["business_name"],
                _table(["Measure", "Value"], rows))
            return 200, "text/html; charset=utf-8", \
                body.encode()
        if path == "/jobs":
            rows = []
            for job in self.svc.list_jobs():
                rows.append([
                    _esc(job["claim_number"]),
                    _esc(job["status"]),
                    _esc(job["rush_level"]),
                    _esc(job["promised_on"]),
                    _money(job["total_cents"], job["currency"]),
                    _money(job["balance_cents"], job["currency"]),
                    "OVERDUE" if job["overdue"] else ""])
            body = _page("Repair jobs", _table(
                ["Claim", "Status", "Rush", "Promised", "Total",
                 "Balance", ""], rows))
            return 200, "text/html; charset=utf-8", body.encode()
        if path == "/customers":
            rows = [[_esc(c["name"]), _esc(c["phone"]),
                     _esc(c["email"]),
                     _money(c["account_balance_cents"],
                            self.svc.settings()["currency"]),
                     _money(c["credit_limit_cents"],
                            self.svc.settings()["currency"])]
                    for c in self.svc.list_customers()]
            body = _page("Customers", _table(
                ["Name", "Phone", "Email", "On account",
                 "Credit limit"], rows))
            return 200, "text/html; charset=utf-8", body.encode()
        if path == "/inventory":
            rows = [[_esc(i["sku"]), _esc(i["name"]),
                     _esc(i["category"]), _esc(i["quantity"]),
                     _esc(i["reorder_level"]),
                     "LOW" if i["quantity"] <= i["reorder_level"]
                     else ""]
                    for i in self.svc.list_inventory()]
            body = _page("Parts inventory", _table(
                ["SKU", "Name", "Category", "Qty", "Reorder",
                 ""], rows))
            return 200, "text/html; charset=utf-8", body.encode()
        if path == "/reports":
            pipeline = self.reports.pipeline()
            rows = [[_esc(stage["status"]), _esc(stage["count"])]
                    for stage in pipeline["stages"]]
            body = _page("Reports",
                         "<h2>Pipeline</h2>" + _table(
                             ["Stage", "Jobs"], rows)
                         + "<p>Full reports: <code>report-*</code> "
                           "CLI commands (JSON).</p>")
            return 200, "text/html; charset=utf-8", body.encode()
        return 404, "text/plain; charset=utf-8", b"not found"


def make_handler(service, port):
    dashboard = Dashboard(service)

    class Handler(BaseHTTPRequestHandler):
        server_version = "WatchDesk/1.0"

        def log_message(self, *args):  # keep the console quiet
            pass

        def _host_ok(self):
            # Exact match only: an allowed name, optionally with a
            # numeric port. No userinfo, suffixes or trailing junk.
            host = self.headers.get("Host", "")
            match = re.fullmatch(
                r"(127\.0\.0\.1|localhost|\[::1\])"
                r"(?::(\d{1,5}))?", host, re.IGNORECASE)
            if not match:
                return False
            return match.group(2) is None \
                or int(match.group(2)) <= 65535

        def _handle(self, send_body=True):
            if not self._host_ok():
                self.send_response(403)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                if send_body:
                    self.wfile.write(b"forbidden host")
                return
            if self.command not in ("GET", "HEAD"):
                self.send_response(405)
                self.send_header("Allow", "GET, HEAD")
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                if send_body:
                    self.wfile.write(b"method not allowed")
                return
            path = urlparse(self.path).path
            status, content_type, body = dashboard.render(path)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if send_body:
                self.wfile.write(body)

        def do_GET(self):
            self._handle(True)

        def do_HEAD(self):
            self._handle(False)

        def do_POST(self):
            self._handle(True)

        def do_PUT(self):
            self._handle(True)

        def do_DELETE(self):
            self._handle(True)

        def do_OPTIONS(self):
            self._handle(True)

        def do_PATCH(self):
            self._handle(True)

        def do_TRACE(self):
            self._handle(True)

        def do_CONNECT(self):
            self._handle(True)

    return Handler


def serve(service, port=8774, open_browser=False):
    server = ThreadingHTTPServer(
        ("127.0.0.1", port), make_handler(service, port))
    url = f"http://127.0.0.1:{port}/"
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    print(f"WatchDesk Pro dashboard at {url} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return url
