"""Read-only localhost dashboard for DanceDesk Pro.

The dashboard only reads: there are no forms and no POST handlers, so
leaving it open on the studio computer cannot change data. Every
value rendered from the database is HTML-escaped.

Threading: the server is threaded, so each request opens its own
database connection (a shared in-memory service is the one
exception; the store lock serializes it). A SQLite connection is
never used from a thread other than through that lock.
"""
from __future__ import annotations

import html
import sys
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .domain import format_cents
from .reports import Reports
from .services import DanceService


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _money(cents, currency=""):
    return _esc(format_cents(int(cents), currency))


def render_dashboard(service, today=None):
    reports = Reports(service)
    summary = reports.summary(today=today)
    currency = service.store.setting("currency")
    day = summary["as_of"]
    sessions = [row for row in service.list_sessions(
        status="scheduled", date_from=day)
        if row["starts_at"][:10] >= day][:25]
    outstanding = reports.outstanding(today=today)["invoices"][:15]
    low_stock = service.list_products(low_stock_only=True)
    overdue_loans = service.list_costume_loans(overdue_only=True,
                                               today=today)
    performances = [p for p in service.list_performances()
                    if p["status"] == "scheduled"
                    and p["starts_at"][:10] >= day][:10]

    cards = "".join(
        f'<div class="card"><div class="num">{_esc(value)}</div>'
        f'<div class="label">{_esc(label)}</div></div>'
        for label, value in [
            ("Active students", summary["active_students"]),
            ("Active enrollments", summary["active_enrollments"]),
            ("Upcoming classes", summary["upcoming_sessions"]),
            ("Waitlist waiting", summary["waitlist_waiting"]),
            ("Make-ups available", summary["makeups_available"]),
            ("Outstanding", format_cents(summary["outstanding_cents"],
                                         currency)),
            ("Costumes on loan", summary["costumes_on_loan"]),
            ("Deposits held", format_cents(
                summary["deposits_held_cents"], currency)),
        ])

    session_rows = "".join(
        "<tr>"
        f"<td>{_esc(s['starts_at'])}</td><td>{_esc(s['style'])}</td>"
        f"<td>{_esc(s['title'])}</td>"
        f"<td>{_esc(s['booked_count'])}/{_esc(s['capacity'])}</td>"
        f"<td>{_esc(s['waitlist_count'])}</td></tr>"
        for s in sessions) or \
        '<tr><td colspan="5">No upcoming classes.</td></tr>'

    invoice_rows = "".join(
        "<tr>"
        f"<td>#{_esc(i['invoice_id'])}</td>"
        f"<td>{_esc(i['student_name'])}</td>"
        f"<td>{_esc(i['kind'])}</td>"
        f"<td>{_money(i['balance_cents'], currency)}</td>"
        f"<td>{_esc(i['days_overdue'])}</td></tr>"
        for i in outstanding) or \
        '<tr><td colspan="5">Nothing outstanding.</td></tr>'

    stock_rows = "".join(
        f"<tr><td>{_esc(p['sku'])}</td><td>{_esc(p['name'])}</td>"
        f"<td>{_esc(p['stock_qty'])}</td></tr>"
        for p in low_stock) or \
        '<tr><td colspan="3">Stock levels are fine.</td></tr>'

    loan_rows = "".join(
        f"<tr><td>{_esc(l['costume_name'])}</td>"
        f"<td>{_esc(l['student_name'])}</td>"
        f"<td>{_esc(l['due_on'])}</td></tr>"
        for l in overdue_loans) or \
        '<tr><td colspan="3">No overdue costumes.</td></tr>'

    performance_rows = "".join(
        f"<tr><td>{_esc(p['starts_at'])}</td>"
        f"<td>{_esc(p['title'])}</td><td>{_esc(p['venue'])}</td>"
        f"<td>{_esc(p['tickets_sold'])}/"
        f"{_esc(p['ticket_capacity'])}</td></tr>"
        for p in performances) or \
        '<tr><td colspan="4">No upcoming performances.</td></tr>'

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(summary['studio_name'])} - DanceDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem;color:#222;
background:#faf7f5}}
h1{{margin-bottom:.2rem}} .sub{{color:#666;margin-top:0}}
.cards{{display:flex;flex-wrap:wrap;gap:1rem;margin:1.5rem 0}}
.card{{background:#fff;border:1px solid #e3d9d2;border-radius:10px;
padding:1rem 1.4rem;min-width:9rem}}
.num{{font-size:1.6rem;font-weight:700}} .label{{color:#666}}
table{{border-collapse:collapse;background:#fff;width:100%;
margin-bottom:2rem}}
th,td{{border:1px solid #e3d9d2;padding:.45rem .7rem;text-align:left}}
th{{background:#f3ece7}}
</style></head><body>
<h1>{_esc(summary['studio_name'])}</h1>
<p class="sub">DanceDesk Pro dashboard (read-only) - as of
{_esc(summary['as_of'])}</p>
<div class="cards">{cards}</div>
<h2>Upcoming classes</h2>
<table><tr><th>Starts</th><th>Style</th><th>Title</th>
<th>Booked</th><th>Waitlist</th></tr>{session_rows}</table>
<h2>Outstanding invoices</h2>
<table><tr><th>Invoice</th><th>Student</th><th>Kind</th>
<th>Balance</th><th>Days overdue</th></tr>{invoice_rows}</table>
<h2>Upcoming performances</h2>
<table><tr><th>Starts</th><th>Title</th><th>Venue</th>
<th>Tickets</th></tr>{performance_rows}</table>
<h2>Overdue costumes</h2>
<table><tr><th>Costume</th><th>Student</th><th>Due</th></tr>
{loan_rows}</table>
<h2>Low stock</h2>
<table><tr><th>SKU</th><th>Product</th><th>Stock</th></tr>
{stock_rows}</table>
</body></html>"""


def make_handler(service_or_path):
    """Handler factory. Given a database path, each request opens
    (and closes) its own connection; given a DanceService (e.g. an
    in-memory one), requests share it under the store lock."""
    def _render():
        if isinstance(service_or_path, DanceService):
            return render_dashboard(service_or_path)
        service = DanceService(service_or_path)
        try:
            return render_dashboard(service)
        finally:
            service.close()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            path = urlparse(self.path).path
            if path not in ("/", "/index.html"):
                self.send_response(404)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"Not found")
                return
            try:
                body = _render().encode("utf-8")
            except Exception as exc:  # never drop the connection
                body = f"Dashboard error: {exc}".encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type",
                                 "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the console quiet
            pass

    return Handler


def make_server(db_path="dancedesk.db", host="127.0.0.1", port=8765):
    """Build (but do not start) the dashboard HTTP server."""
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"WARNING: binding the dashboard to {host} exposes "
              "student names, balances and overdue loans to other "
              "devices on the network. The dashboard has no login; "
              "only do this on a network you trust.",
              file=sys.stderr)
    # Initialize the schema once up front so a bad path fails here,
    # not on the first request.
    if db_path != ":memory:":
        DanceService(db_path).close()
        return ThreadingHTTPServer((host, port), make_handler(db_path))
    service = DanceService(db_path)
    return ThreadingHTTPServer((host, port), make_handler(service))


def serve(db_path="dancedesk.db", host="127.0.0.1", port=8765):
    """Serve the read-only dashboard on localhost until Ctrl+C."""
    server = make_server(db_path, host=host, port=port)
    print(f"DanceDesk Pro dashboard at http://{host}:{port}/ "
          "(read-only, Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
