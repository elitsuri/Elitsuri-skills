"""Local web dashboard for ShoeDesk Pro.

Read-only, localhost only, no external assets. The Host header is
validated strictly against DNS rebinding; all output is
HTML-escaped. Mutations only happen through the CLI/service layer.
"""
from __future__ import annotations

import html
import re
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import domain as d
from .errors import ShoeError, ValidationError
from .reports import Reports

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
_HOST_RE = re.compile(
    r"^(?:\[(?P<v6>::1)\]|(?P<name>localhost\.?|127\.0\.0\.1))"
    r"(?::(?P<port>\d{1,5}))?$", re.IGNORECASE)


def _host_is_local(host_header):
    if not host_header or not isinstance(host_header, str):
        return False
    match = _HOST_RE.match(host_header.strip())
    if not match:
        return False
    port = match.group("port")
    if port is not None and not 1 <= int(port) <= 65535:
        return False
    return True


def _esc(value):
    return html.escape("" if value is None else str(value),
                       quote=True)


def _money(cents, currency):
    return _esc(d.format_money(cents or 0, currency))


def _page(title, body):
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - ShoeDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:64rem;
padding:0 1rem;color:#222;background:#fff}}
nav a{{margin-right:1rem}} table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #ccc;padding:.4rem .6rem;text-align:left}}
.cards{{display:flex;flex-wrap:wrap;gap:1rem}}
.card{{border:1px solid #ccc;border-radius:.5rem;padding:1rem;min-width:10rem}}
.card b{{font-size:1.4rem;display:block}} .warn{{color:#b00}}
</style></head><body>
<nav><a href="/">Dashboard</a><a href="/jobs">Jobs</a>
<a href="/customers">Customers</a><a href="/inventory">Inventory</a>
<a href="/reports">Reports</a></nav>
<h1>{_esc(title)}</h1>{body}
<footer><p>ShoeDesk Pro - local-first, your data stays on this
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
            ("Customers", summary["customers"]),
            ("Open jobs", summary["jobs_open"]),
            ("Overdue jobs", summary["overdue_jobs"]),
            ("Ready / unclaimed", summary["ready_jobs"]),
            ("Low-stock items", summary["low_stock_items"]),
            ("Open claims", summary["open_claims"]),
            ("Net collected", d.format_money(
                summary["net_collected_cents"], currency)),
            ("Outstanding", d.format_money(
                summary["outstanding_cents"], currency)),
        ))
    warnings = ""
    for item in service.low_stock_items():
        warnings += (f'<p class="warn">Low stock: '
                     f'{_esc(item["sku"])} {_esc(item["name"])} '
                     f'({_esc(item["quantity"])} '
                     f'{_esc(item["unit"])})</p>')
    if summary.get("mixed_currencies"):
        others = ", ".join(
            f'{code} balance '
            f'{d.format_money(entry["balance_cents"], code)}'
            for code, entry in sorted(
                summary["by_currency"].items())
            if code != currency)
        warnings += (f'<p class="warn">Money cards show '
                     f'{_esc(currency)} only; other currencies: '
                     f'{_esc(others)}</p>')
    overdue = reports.overdue()
    customers = {c["id"]: c["name"] for c in
                 service.list_customers(include_inactive=True)}
    job_rows = [[_esc(j["ticket_number"]),
                 _esc(customers.get(j["customer_id"], "")),
                 _esc(j["status"]), _esc(j["promised_on"]),
                 _esc(j["days_overdue"])]
                for j in overdue["jobs"]]
    ready_rows = [[_esc(j["ticket_number"]),
                   _esc(customers.get(j["customer_id"], "")),
                   _esc(j["status"]), _esc(j["days_ready"]),
                   _money(j["balance_cents"], j["currency"])]
                  for j in overdue["ready"]]
    body = (f'<div class="cards">{cards}</div>{warnings}'
            f"<h2>Overdue jobs</h2>"
            + _table(["Ticket", "Customer", "Status", "Promised",
                      "Days overdue"], job_rows)
            + "<h2>Ready / unclaimed</h2>"
            + _table(["Ticket", "Customer", "Status", "Days ready",
                      "Balance"], ready_rows))
    return _page("Dashboard", body)


def render_jobs(service):
    customers = {c["id"]: c["name"] for c in
                 service.list_customers(include_inactive=True)}
    rows = []
    for job in service.list_jobs():
        tags = ", ".join(item["tag_code"] for item in
                         service.job_items(job["id"]))
        rows.append([
            _esc(job["ticket_number"]),
            _esc(customers.get(job["customer_id"], "")),
            _esc(tags), _esc(job["status"]),
            _esc(job["promised_on"]),
            _money(job["total_cents"], job["currency"]),
            _money(job["balance_cents"], job["currency"]),
            "overdue" if job["overdue"] else ""])
    return _page("Jobs", _table(
        ["Ticket", "Customer", "Tags", "Status", "Promised",
         "Total", "Balance", ""], rows))


def render_customers(service):
    rows = [[_esc(c["name"]), _esc(c["phone"]), _esc(c["email"]),
             _esc(c["source"]),
             "active" if c["active"] else "inactive"]
            for c in service.list_customers(include_inactive=True)]
    return _page("Customers", _table(
        ["Name", "Phone", "Email", "Source", "State"], rows))


def render_inventory(service):
    rows = [[_esc(i["sku"]), _esc(i["name"]), _esc(i["category"]),
             _esc(i["quantity"]), _esc(i["unit"]),
             _esc(i["reorder_level"]),
             "low" if i["low_stock"] else ""]
            for i in service.list_inventory(include_inactive=True)]
    return _page("Inventory", _table(
        ["SKU", "Name", "Category", "Qty", "Unit", "Reorder", ""],
        rows))


def render_reports(service):
    reports = Reports(service)
    summary = reports.summary()
    pipeline = reports.pipeline()
    currency = summary["currency"]
    pipeline_rows = [[_esc(status), _esc(count),
                      _money(pipeline["value_cents"][status],
                             currency)]
                     for status, count in pipeline["counts"].items()]
    revenue_rows = [[_esc(r["currency"]), _esc(r["category"]),
                     _esc(r["lines"]),
                     _money(r["revenue_cents"], r["currency"])]
                    for r in reports.revenue_by_service()["rows"]]
    balance_rows = [[_esc(r["customer_name"]), _esc(r["currency"]),
                     _esc(r["jobs"]),
                     _money(r["balance_cents"], r["currency"])]
                    for r in reports.customer_balances()["rows"]]
    body = ("<h2>Pipeline</h2>"
            + _table(["Status", "Jobs", "Value"], pipeline_rows)
            + "<h2>Revenue by service</h2>"
            + _table(["Currency", "Category", "Lines", "Revenue"],
                     revenue_rows)
            + "<h2>Customer balances</h2>"
            + _table(["Customer", "Currency", "Jobs", "Balance"],
                     balance_rows))
    return _page("Reports", body)


_ROUTES = {
    "/": render_dashboard,
    "/jobs": render_jobs,
    "/customers": render_customers,
    "/inventory": render_inventory,
    "/reports": render_reports,
}


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ShoeDeskPro/1.0"

        def log_message(self, *args):
            pass

        def _send(self, status, body, content_type="text/html",
                  head_only=False):
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type",
                             f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(payload)

        def _handle_get(self, head_only=False):
            if not _host_is_local(self.headers.get("Host", "")):
                self._send(403, _page("Forbidden",
                                      "<p>Local access only.</p>"),
                           head_only=head_only)
                return
            path = urlparse(self.path).path
            if path == "/health":
                self._send(200, '{"status": "ok"}',
                           "application/json", head_only=head_only)
                return
            renderer = _ROUTES.get(path)
            if renderer is None:
                self._send(404, _page("Not found",
                                      "<p>No such page.</p>"),
                           head_only=head_only)
                return
            try:
                self._send(200, renderer(service),
                           head_only=head_only)
            except ShoeError as exc:
                self._send(500, _page("Error",
                                      f"<p>{_esc(exc)}</p>"),
                           head_only=head_only)

        def do_GET(self):
            self._handle_get()

        def do_HEAD(self):
            self._handle_get(head_only=True)

        def _method_not_allowed(self):
            if not _host_is_local(self.headers.get("Host", "")):
                self._send(403, _page("Forbidden",
                                      "<p>Local access only.</p>"))
                return
            self._send(405, _page(
                "Read-only",
                "<p>The dashboard is read-only; use the CLI.</p>"))

        do_POST = _method_not_allowed
        do_PUT = _method_not_allowed
        do_DELETE = _method_not_allowed
        do_PATCH = _method_not_allowed
        do_OPTIONS = _method_not_allowed
        do_TRACE = _method_not_allowed
        do_CONNECT = _method_not_allowed

    return Handler


def make_server(service, host="127.0.0.1", port=8773):
    if host not in LOCAL_HOSTS:
        raise ValidationError(
            "dashboard binds to localhost only", "HOST")
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 0 <= port <= 65535:
        raise ValidationError("port must be between 0 and 65535",
                              "HOST")
    return ThreadingHTTPServer((host, port), make_handler(service))


def serve(service, host="127.0.0.1", port=8773, open_browser=False):
    server = make_server(service, host, port)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    print(f"ShoeDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
