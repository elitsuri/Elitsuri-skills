"""Localhost read-only dashboard for KeyDesk Pro.

Security posture: binds 127.0.0.1 only, serves GET only (anything
else is 405), validates the Host header against an allowlist (DNS
rebinding cannot reach it under another name), escapes every value
rendered into HTML, and sends no-store / nosniff / frame-deny
headers. It never mutates the database.
"""
from __future__ import annotations

import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .domain import format_money
from .reports import Reports

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _esc(value):
    return html.escape("" if value is None else str(value),
                       quote=True)


def _money(cents, currency=""):
    return format_money(cents, currency)


def render_dashboard(service):
    reports = Reports(service)
    summary = reports.summary()
    jobs = service.list_jobs()
    open_jobs = [j for j in jobs
                 if j["status"] not in ("completed", "cancelled",
                                        "disposed")]
    low = service.low_stock()
    warnings = service.staff_expiry_warnings()
    outstanding = service.outstanding_keys()
    currency = summary["currency"]

    def rows(items, cells):
        return "".join(
            "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in cells(i))
            + "</tr>" for i in items) or \
            '<tr><td colspan="6">Nothing here.</td></tr>'

    job_rows = rows(open_jobs[:50], lambda j: (
        j["ticket_number"], j["kind"], j["status"],
        j["promised_on"], _money(j["total_cents"], j["currency"])))
    low_rows = rows(low, lambda i: (
        i["sku"], i["name"], i["keyway_profile"], i["quantity"],
        i["reorder_level"]))
    warn_rows = rows(warnings, lambda w: (
        w["name"], w["kind"], w["state"], w["expires_on"] or "—"))
    key_rows = rows(outstanding[:50], lambda k: (
        k["tag_code"], k["level"], k["holder_name"], k["issued_on"]))
    collected = ", ".join(
        _money(v, c) for c, v in
        sorted(summary["collected_by_currency"].items())) or "—"
    outstanding_money = ", ".join(
        _money(v, c) for c, v in
        sorted(summary["outstanding_by_currency"].items())) or "—"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(summary['shop_name'])} — KeyDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem;background:#101418;
color:#e8edf2}} h1{{font-size:1.5rem}} h2{{font-size:1.1rem;
margin-top:2rem}} table{{border-collapse:collapse;width:100%}}
td,th{{border-bottom:1px solid #2a333d;padding:.4rem .6rem;
text-align:left}} .cards{{display:flex;gap:1rem;flex-wrap:wrap}}
.card{{background:#1a2129;border:1px solid #2a333d;border-radius:8px;
padding:1rem;min-width:10rem}} .card b{{font-size:1.4rem;
display:block}} .muted{{color:#9fb0c0}}
</style></head><body>
<h1>{_esc(summary['shop_name'])}</h1>
<p class="muted">KeyDesk Pro dashboard (read-only) · as of
{_esc(summary['as_of'])} · default currency {_esc(currency)}</p>
<div class="cards">
<div class="card"><b>{summary['open_jobs']}</b>open jobs</div>
<div class="card"><b>{summary['overdue_jobs']}</b>overdue</div>
<div class="card"><b>{summary['ready_uncollected']}</b>ready /
uncollected</div>
<div class="card"><b>{summary['customers']}</b>customers</div>
<div class="card"><b>{summary['outstanding_keys']}</b>keys issued
out</div>
<div class="card"><b>{summary['low_stock_items']}</b>low-stock
items</div>
</div>
<p>Collected: {_esc(collected)}<br>
Outstanding on open jobs: {_esc(outstanding_money)}</p>
<h2>Open jobs</h2>
<table><tr><th>Ticket</th><th>Kind</th><th>Status</th>
<th>Promised</th><th>Total</th></tr>{job_rows}</table>
<h2>Low stock (blanks, cylinders, hardware)</h2>
<table><tr><th>SKU</th><th>Name</th><th>Keyway</th><th>Qty</th>
<th>Reorder at</th></tr>{low_rows}</table>
<h2>Licence / insurance warnings</h2>
<table><tr><th>Staff</th><th>Kind</th><th>State</th>
<th>Expires</th></tr>{warn_rows}</table>
<h2>Keys currently issued (master systems)</h2>
<table><tr><th>Tag</th><th>Level</th><th>Holder</th>
<th>Issued</th></tr>{key_rows}</table>
</body></html>"""


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        server_version = "KeyDeskPro/1.0"

        def log_message(self, *args):  # keep the console quiet
            pass

        def _host_ok(self):
            host = (self.headers.get("Host") or "").strip()
            if host.startswith("["):
                # [::1] or [::1]:port only; trailing junk such as
                # [::1]evil.com is rejected.
                end = host.find("]")
                if end < 0:
                    return False
                name, rest = host[1:end], host[end + 1:]
                if rest and not (rest.startswith(":")
                                 and rest[1:].isdigit()):
                    return False
            elif ":" in host:
                name, _, port = host.rpartition(":")
                if not port.isdigit():
                    return False
            else:
                name = host
            # A single trailing dot (localhost.) is the same host.
            if name.endswith("."):
                name = name[:-1]
            return name.lower() in _ALLOWED_HOSTS

        def _send(self, status, body, content_type="text/html"):
            payload = body.encode("utf-8") \
                if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type",
                             f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src "
                             "'unsafe-inline'")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        def do_GET(self):
            if not self._host_ok():
                self._send(403, "Forbidden host", "text/plain")
                return
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                self._send(200, render_dashboard(service))
            elif parsed.path == "/health":
                self._send(200, '{"status": "ok"}',
                           "application/json")
            elif parsed.path == "/api/summary":
                import json
                self._send(200, json.dumps(
                    Reports(service).summary(), sort_keys=True),
                    "application/json")
            else:
                self._send(404, "Not found", "text/plain")

        def _method_not_allowed(self):
            if not self._host_ok():
                self._send(403, "Forbidden host", "text/plain")
                return
            self._send(405, "Read-only dashboard", "text/plain")

        do_HEAD = do_GET
        do_POST = _method_not_allowed
        do_PUT = _method_not_allowed
        do_PATCH = _method_not_allowed
        do_DELETE = _method_not_allowed
        do_OPTIONS = _method_not_allowed
        do_TRACE = _method_not_allowed
        do_CONNECT = _method_not_allowed

    return Handler


def serve(service, port=8774, open_browser=False):
    server = ThreadingHTTPServer(("127.0.0.1", port),
                                 make_handler(service))
    url = f"http://127.0.0.1:{port}/"
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    print(f"KeyDesk Pro dashboard at {url} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
