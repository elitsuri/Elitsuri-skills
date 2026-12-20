"""Localhost web dashboard for LaundryDesk Pro (read-only).

Standard library http.server only. Binds to 127.0.0.1 by default and
rejects non-local Host headers (DNS-rebinding guard). All dynamic
text is HTML-escaped. Mutations happen through the CLI, never here.
"""
from __future__ import annotations

import html
import ipaddress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import domain as d
from .errors import ValidationError
from .reports import Reports


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _money(cents, currency):
    return _esc(d.format_money(cents, currency))


def _page(title, body):
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} — LaundryDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:64rem;
padding:0 1rem;color:#1c2733;background:#f7f9fb}}
nav a{{margin-right:1rem;color:#0b5cad;text-decoration:none;font-weight:600}}
table{{border-collapse:collapse;width:100%;background:#fff;margin:1rem 0}}
th,td{{border:1px solid #d7e0e8;padding:.45rem .6rem;text-align:left}}
th{{background:#eaf2f8}}
.cards{{display:flex;gap:1rem;flex-wrap:wrap}}
.card{{background:#fff;border:1px solid #d7e0e8;border-radius:.5rem;
padding:1rem;min-width:10rem}}
.card b{{font-size:1.6rem;display:block}}
.badge{{background:#eaf2f8;border-radius:1rem;padding:.1rem .6rem}}
.overdue{{color:#b00020;font-weight:700}}
</style></head><body>
<nav><a href="/">Dashboard</a><a href="/orders">Orders</a>
<a href="/customers">Customers</a><a href="/machines">Machines</a>
<a href="/reports">Reports</a></nav>
<h1>{_esc(title)}</h1>{body}
<footer><small>LaundryDesk Pro — local data only, nothing leaves
this computer.</small></footer></body></html>"""


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows)
    if not rows:
        body = (f'<tr><td colspan="{len(headers)}">Nothing here yet.'
                f"</td></tr>")
    return f"<table><tr>{head}</tr>{body}</table>"


def render_dashboard(service):
    reports = Reports(service)
    summary = reports.summary()
    currency = summary["currency"]
    cards = "".join(
        f'<div class="card"><b>{_esc(value)}</b>{_esc(label)}</div>'
        for label, value in (
            ("Orders in shop", summary["orders_in_shop"]),
            ("Overdue", summary["overdue_orders"]),
            ("Ready / unclaimed", summary["ready_unclaimed"]),
            ("Customers", summary["customers"]),
            ("Open balance",
             d.format_money(summary["open_balance_cents"], currency)),
            ("Net collected",
             d.format_money(summary["net_collected_cents"], currency)),
        ))
    status_rows = [(f'<span class="badge">{_esc(status)}</span>',
                    _esc(count))
                   for status, count in
                   summary["orders_by_status"].items() if count]
    overdue = reports.overdue_orders()
    overdue_rows = [(
        _esc(o["ticket_number"]), _esc(o["status"]),
        f'<span class="overdue">{_esc(o["promised_at"][:16])}</span>',
        _money(o["balance_due_cents"], currency)) for o in overdue]
    body = (f'<div class="cards">{cards}</div>'
            f"<h2>Orders by stage</h2>"
            f"{_table(['Stage', 'Orders'], status_rows)}"
            f"<h2>Overdue orders</h2>"
            f"{_table(['Ticket', 'Stage', 'Promised', 'Balance due'], overdue_rows)}")
    return _page(summary["business_name"], body)


def render_orders(service):
    currency = service.settings()["currency"]
    customers = {c["id"]: c["name"]
                 for c in service.list_customers(include_inactive=True)}
    rows = []
    for order in service.list_orders():
        promised = _esc(order["promised_at"][:16])
        if order["is_overdue"]:
            promised = f'<span class="overdue">{promised}</span>'
        rows.append((
            _esc(order["ticket_number"]),
            _esc(customers.get(order["customer_id"], "")),
            f'<span class="badge">{_esc(order["status"])}</span>',
            _esc(order["rush"]), _esc(order["garment_count"]),
            promised, _money(order["total_cents"], currency),
            _money(order["balance_due_cents"], currency)))
    return _page("Orders", _table(
        ["Ticket", "Customer", "Stage", "Rush", "Pieces", "Promised",
         "Total", "Balance due"], rows))


def render_customers(service):
    currency = service.settings()["currency"]
    rows = [(
        _esc(c["name"]), _esc(c["phone"]), _esc(c["email"]),
        _esc(c["zone"]), _esc(c["starch"]), _esc(c["fragrance"]),
        _money(c["account_balance_cents"], currency),
        _esc(c["loyalty_points"]))
        for c in service.list_customers()]
    return _page("Customers", _table(
        ["Name", "Phone", "Email", "Zone", "Starch", "Fragrance",
         "Account owed", "Loyalty points"], rows))


def render_machines(service):
    rows = []
    for machine in service.list_machines():
        reason = machine["block_reason"]
        state = (f'<span class="overdue">{_esc(reason)}</span>'
                 if reason else _esc(machine["status"]))
        rows.append((
            _esc(machine["name"]), _esc(machine["kind"]),
            _esc(f"{machine['capacity_grams'] / 1000:.1f} kg"),
            state, _esc(machine["cycles"]),
            _esc(machine["next_maintenance_on"])))
    return _page("Machines", _table(
        ["Name", "Kind", "Capacity", "State", "Cycles",
         "Next maintenance"], rows))


def render_reports(service):
    reports = Reports(service)
    currency = service.settings()["currency"]
    service_rows = [(
        _esc(r["service_type"]), _esc(r["pieces"]),
        _money(r["revenue_cents"], currency))
        for r in reports.revenue_by_service() if r["lines"]]
    turnaround = reports.turnaround()
    claims = reports.claims_summary()
    low = [(_esc(i["sku"]), _esc(i["name"]),
            _esc(f"{i['quantity']} {i['unit']}"),
            _esc(i["reorder_point"])) for i in reports.low_stock()]
    body = (
        f"<h2>Revenue by service</h2>"
        f"{_table(['Service', 'Pieces', 'Revenue'], service_rows)}"
        f"<h2>Turnaround</h2><p>Measured orders: "
        f"{_esc(turnaround['orders_measured'])}; average hours: "
        f"{_esc(turnaround['average_hours'])}; on-time rate: "
        f"{_esc(turnaround['on_time_rate'])}</p>"
        f"<h2>Claims</h2><p>Total {_esc(claims['total'])}, "
        f"approved {_money(claims['approved_cents'], currency)}, "
        f"paid {_money(claims['paid_cents'], currency)}</p>"
        f"<h2>Low stock</h2>"
        f"{_table(['SKU', 'Item', 'In stock', 'Reorder at'], low)}")
    return _page("Reports", body)


_ROUTES = {
    "/": render_dashboard,
    "/orders": render_orders,
    "/customers": render_customers,
    "/machines": render_machines,
    "/reports": render_reports,
}


def _host_is_local(host_header):
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):
        host = host[1:].split("]")[0]
    else:
        host = host.split(":")[0]
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LaundryDeskPro/1.0"

        def log_message(self, *args):  # keep the console quiet
            pass

        def _send(self, code, body, content_type="text/html"):
            payload = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type",
                             f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            if not _host_is_local(self.headers.get("Host", "")):
                self._send(403, "Forbidden: local access only",
                           "text/plain")
                return
            path = urlparse(self.path).path
            if path == "/health":
                self._send(200, "ok", "text/plain")
                return
            renderer = _ROUTES.get(path)
            if renderer is None:
                self._send(404, _page("Not found",
                                      "<p>No such page.</p>"))
                return
            try:
                self._send(200, renderer(service))
            except Exception as exc:  # never leak a traceback page
                self._send(500, _page("Error",
                                      f"<p>{_esc(exc)}</p>"))

        def _method_not_allowed(self):
            self._send(405, "Method not allowed: dashboard is "
                            "read-only", "text/plain")

        do_POST = _method_not_allowed
        do_PUT = _method_not_allowed
        do_DELETE = _method_not_allowed
        do_PATCH = _method_not_allowed

    return Handler


def make_server(service, host="127.0.0.1", port=8769):
    # The dashboard shows customer details and has no login, so it
    # must never be reachable from the LAN: non-loopback binds are
    # refused outright (a spoofed Host header is not a boundary
    # once the socket is network-reachable).
    if not _host_is_local(host):
        raise ValidationError(
            f"dashboard host must be loopback (127.0.0.1 or "
            f"localhost), not {host!r}", "HOST")
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 0 <= port <= 65535:
        raise ValidationError(f"invalid port: {port!r}", "PORT")
    return ThreadingHTTPServer((host, port), make_handler(service))


def serve(service, host="127.0.0.1", port=8769, open_browser=False):
    server = make_server(service, host, port)
    url = f"http://{host}:{server.server_address[1]}/"
    print(f"LaundryDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
