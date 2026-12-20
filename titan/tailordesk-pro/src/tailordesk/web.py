"""Local web dashboard for TailorDesk Pro.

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
from .errors import ValidationError, TailorError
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
<title>{_esc(title)} - TailorDesk Pro</title>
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
<a href="/clients">Clients</a><a href="/reports">Reports</a></nav>
<h1>{_esc(title)}</h1>{body}
<footer><p>TailorDesk Pro - local-first, your data stays on this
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
            ("Clients", summary["clients"]),
            ("Open jobs", summary["jobs_open"]),
            ("Overdue jobs", summary["overdue_jobs"]),
            ("Ready / unclaimed", summary["ready_jobs"]),
            ("Upcoming fittings", summary["upcoming_fittings"]),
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
    clients = {c["id"]: c["name"]
               for c in service.list_clients(include_inactive=True)}
    garments = {g["id"]: g["tag"]
                for g in service.list_garments()}
    job_rows = [[_esc(j["id"]), _esc(clients.get(j["client_id"], "")),
                 _esc(garments.get(j["garment_id"], "")),
                 _esc(j["status"]), _esc(j["promised_on"]),
                 _esc(j["days_overdue"])]
                for j in overdue["jobs"]]
    ready_rows = [[_esc(j["id"]),
                   _esc(clients.get(j["client_id"], "")),
                   _esc(garments.get(j["garment_id"], "")),
                   _esc(j["status"]), _esc(j["days_ready"]),
                   _money(j["balance_cents"], j["currency"])]
                  for j in overdue["ready"]]
    fitting_rows = [[_esc(f["starts_at"]), _esc(f["kind"]),
                     _esc(f["job_id"]), _esc(f["room"])]
                    for f in service.list_fittings(
                        upcoming_only=True)[:20]]
    body = (f'<div class="cards">{cards}</div>{warnings}'
            f"<h2>Overdue jobs</h2>"
            + _table(["Job", "Client", "Tag", "Status", "Promised",
                      "Days overdue"], job_rows)
            + "<h2>Ready / unclaimed</h2>"
            + _table(["Job", "Client", "Tag", "Status", "Days ready",
                      "Balance"], ready_rows)
            + "<h2>Upcoming fittings</h2>"
            + _table(["Starts", "Kind", "Job", "Room"],
                     fitting_rows))
    return _page(summary["business_name"], body)


def render_jobs(service):
    clients = {c["id"]: c["name"]
               for c in service.list_clients(include_inactive=True)}
    garments = {g["id"]: g for g in service.list_garments()}
    rows = []
    for job in service.list_jobs():
        garment = garments.get(job["garment_id"], {})
        rows.append([_esc(job["id"]),
                     _esc(clients.get(job["client_id"], "")),
                     _esc(garment.get("tag", "")),
                     _esc(garment.get("garment_type", "")),
                     _esc(job["status"]), _esc(job["rush_tier"]),
                     _esc(job["promised_on"]),
                     _money(job["total_cents"], job["currency"]),
                     _money(job["balance_cents"], job["currency"])])
    return _page("Jobs", _table(
        ["ID", "Client", "Tag", "Garment", "Status", "Rush",
         "Promised", "Total", "Balance"], rows))


def render_clients(service):
    rows = []
    for client in service.list_clients(include_inactive=True):
        balance = service.client_balance(client["id"])
        profile = service.latest_measurement_profile(client["id"])
        balances = "; ".join(
            d.format_money(entry["balance_cents"], code)
            for code, entry in sorted(
                balance["by_currency"].items())) or d.format_money(
                    0, service.settings()["currency"])
        rows.append([_esc(client["id"]), _esc(client["name"]),
                     _esc(client["email"]), _esc(client["phone"]),
                     _esc(balance["jobs"]),
                     _esc(profile["version"] if profile else "-"),
                     _esc(balances)])
    return _page("Clients", _table(
        ["ID", "Name", "Email", "Phone", "Jobs",
         "Measurement version", "Balance"], rows))


def render_reports(service):
    reports = Reports(service)
    currency = service.settings()["currency"]
    months = _table(
        ["Month", "Currency", "Collected", "Refunded", "Net"],
        [[_esc(m["month"]), _esc(m["currency"]),
          _money(m["collected_cents"], m["currency"]),
          _money(m["refunded_cents"], m["currency"]),
          _money(m["net_cents"], m["currency"])]
         for m in reports.revenue_by_month()])
    alterations = _table(
        ["Alteration", "Currency", "Lines", "Quantity", "Value"],
        [[_esc(a["alteration_type"]), _esc(a["currency"]),
          _esc(a["lines"]), _esc(a["quantity"]),
          _money(a["value_cents"], a["currency"])]
         for a in reports.revenue_by_alteration()])
    payroll = _table(
        ["Tailor", "Done", "Piece", "Hourly", "Unpaid"],
        [[_esc(p["tailor"]), _esc(p["assignments"]),
          _money(p["piece_cents"], currency),
          _money(p["hourly_cents"], currency),
          _money(p["unpaid_cents"], currency)]
         for p in service.payroll()])
    on_time = reports.on_time_rate()
    percent = on_time["on_time_percent"]
    percent_text = "n/a" if percent is None else f"{percent}%"
    body = (f"<p>On-time ready rate: {_esc(on_time['on_time'])} of "
            f"{_esc(on_time['eligible'])} "
            f"({_esc(percent_text)})</p>"
            f"<h2>Revenue by month</h2>{months}"
            f"<h2>Value by alteration type</h2>{alterations}"
            f"<h2>Payroll</h2>{payroll}")
    return _page("Reports", body)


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
    return port is None or 1 <= int(port) <= 65535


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
                elif path == "/jobs":
                    body = render_jobs(service)
                elif path == "/clients":
                    body = render_clients(service)
                elif path == "/reports":
                    body = render_reports(service)
                else:
                    self._send(404, _page("Not found",
                                          "<p>Unknown page.</p>"))
                    return
            except TailorError as exc:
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


def make_server(service, host="127.0.0.1", port=8771):
    if host not in LOCAL_HOSTS:
        raise ValidationError(
            "dashboard binds to localhost only", "HOST")
    server_class = (_ThreadingHTTPServerV6 if host == "::1"
                    else ThreadingHTTPServer)
    return server_class((host, port), make_handler(service))


def serve(service, host="127.0.0.1", port=8771, open_browser=False):
    server = make_server(service, host, port)
    shown_host = f"[{host}]" if ":" in host else host
    url = f"http://{shown_host}:{server.server_address[1]}/"
    print(f"TailorDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return url
